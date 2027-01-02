"""asset 的 run 执行器：把「领到的 run」交给模块内的真实动作。

## 为什么需要这一层

``common/run_dispatch.handle_run_dispatch`` 只做**与模块无关**的契约动作；
「``asset.parse`` / ``asset.compliance`` 具体要干什么」只有本模块知道。

``asset.parse`` 的入库接口（``AS-*``，``api/routes/ai_paths.py``）建 run 时
**同一事务**写死 ``asset_parse_task.workflow_run_id``（该列 NOT NULL、有指向
``asset_workflow_run`` 的外键），所以解析是确定的一对一：

```
run_id → asset_parse_task.workflow_run_id → parse_id → handle_parse
```

``asset.compliance`` 走**另一条支路**（`31:536`）：纯文本/timeline 没有 parse_task，
输入冻结在 ``asset_workflow_step`` 的 ``compliance_input`` 快照里，执行器只读快照、
只跑 ``application/compliance.py``，绝不为了凑解析链路去插一条假素材。本轮只服务
text target；asset/timeline 待跨模块证据能力就绪后扩展。

## 收尾口径

执行器**一次调用就是终态**：

| run_type / 结果 | run |
| --- | --- |
| ``asset.parse`` 的 ``ready``（含重复投递的 ``unchanged``） | ``succeeded`` |
| ``asset.parse`` 的 ``failed``（前置条件阻断 / 远端失败） | ``failed`` + 原业务 ``error_code`` |
| ``asset.compliance`` 的 ``allow`` | ``succeeded`` |
| ``asset.compliance`` 的 ``reject`` / ``needs_review`` | ``failed`` + ``E2002`` / ``E1002`` |
| 抛异常（如 ``PortNotConfiguredError``） | 由 ``run_dispatch`` 落 ``retrying``/``dead`` |

终态都带 ``lease_epoch`` CAS；冲突必须抛错，不能让旧 worker 覆盖新结果。
"""

from __future__ import annotations

import json
import secrets
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import text

from sparkrise.common.config.settings import get_settings
from sparkrise.common.contracts.errors import (
    DependencyUnavailableError,
    NotFoundError,
    ReasonCode,
    ValidationError,
)
from sparkrise.common.observability.logging import get_logger, log_extra
from sparkrise.common.storage import (
    EXPORT_FILE_BUCKET,
    ObjectStoragePort,
    build_object_key,
    build_object_storage,
)
from sparkrise.common.workflow import WorkflowRunRepository
from sparkrise.modules.asset.application.compliance import (
    RULE_VERSION,
    BannedWords,
    BrandvaultCheckResult,
    ReviewInput,
    evaluate,
)
from sparkrise.modules.asset.application.exporting import complete_export
from sparkrise.modules.asset.application.media_export import render_publish_export
from sparkrise.modules.asset.application.tasks import handle_parse
from sparkrise.modules.asset.infrastructure.persistence.artifact_repository import (
    ArtifactRepository,
    ExportRepository,
)
from sparkrise.modules.asset.infrastructure.persistence.processing_repository import (
    ParseTaskRepository,
)
from sparkrise.modules.asset.infrastructure.persistence.profile_repository import (
    BrandProfileRepository,
)
from sparkrise.modules.asset.infrastructure.persistence.repositories import (
    ObjectManifestRepository,
)

log = get_logger("asset.run_executor")

#: 业务状态 → run 终态（``handle_parse`` 有 ``ready`` / ``failed`` 两个终态）。
_STATUS_TO_RUN: dict[str, str] = {"ready": "succeeded", "failed": "failed"}

#: `31:537` 的裁决 → run 终态与错误码。
#:
#: 错误码的分层口径（`03:212/215`）：
#: - 确定性规则命中（品牌禁用词等自动判定）→ ``E2002``，T-IF12 的
#:   「自动规则命中 422 E2002」；
#: - 已确认人工审核不通过 → ``E3003``（本 runner 不产人工审核结论）；
#: - 必需规则 unknown（缺规则/依赖）→ ``E1002``，不伪造 allow。
#: 所以 ``reject`` 落 E2002 而不是 E3003，也不是 409（`47` CHG-004 R3）。
_DECISION_TO_RUN: dict[str, tuple[str, str | None]] = {
    "allow": ("succeeded", None),
    "reject": ("failed", "E2002"),
    "needs_review": ("failed", "E1002"),
}

#: `26:3634` audit_record.result 的允许值只有 pass/reject/unknown。
_DECISION_TO_RESULT: dict[str, str] = {
    "allow": "pass",
    "reject": "reject",
    "needs_review": "unknown",
}

_COMPLIANCE_STEP_KEY = "compliance_input"
_COMPLIANCE_REVISION = 1
_COMPLIANCE_RUN_TYPE = "asset.compliance"

#: 不扣点时的释放短码（``31:540``：已确认 reject / needs_review 走失败不扣点）。
_RELEASE_REASONS: dict[str, str] = {
    "reject": "COMPLIANCE_REJECTED",
    "needs_review": "COMPLIANCE_NEEDS_REVIEW",
}

#: 存储信封版本；与视图内部的 schema_version（业务视图版本）是两个维度。
_VIEW_ENVELOPE = "safety-review-view.v1"


@dataclass(frozen=True, slots=True)
class _InnerEnvelope:
    """``handle_*`` 需要的最小信封（``scope`` + ``payload``）。"""

    scope: Any
    payload: dict[str, Any]


async def execute_asset_parse_run(
    session: Any,
    run: dict[str, Any],
    envelope: Any,
    ctx: Any = None,
    *,
    lease: dict[str, Any],
) -> dict[str, Any]:
    """``asset.parse``：转写（或直接用给定文本）→ 分块 → 落 chunk → 收尾。"""
    tenant_id = str(run["tenant_id"])
    run_id = str(run["run_id"])
    task = await ParseTaskRepository().get_by_run_id(
        session, tenant_id=tenant_id, run_id=run_id
    )
    if task is None:
        raise NotFoundError(message=f"run {run_id} 对应的解析任务不存在")

    from datetime import UTC, datetime
    from random import uniform

    runs = WorkflowRunRepository("asset")
    if lease["deadline_at"] <= datetime.now(UTC):
        status = await runs.defer_external(
            session, tenant_id=tenant_id, run_id=run_id, lease_epoch=int(lease["lease_epoch"]),
            deadline_at=lease["deadline_at"], delay_seconds=1, reconcile=True,
        )
        return {"parse_id": task["parse_id"], "run_status": status}

    result = await handle_parse(
        session,
        _InnerEnvelope(scope=envelope.scope, payload={"parse_id": str(task["parse_id"])}),
    )
    if result.get("status") == "parsing":
        attempt = int(lease["attempt_no"])
        interval = 3 if attempt == 1 else min(60, 15 * max(1, attempt - 1))
        status = await runs.defer_external(
            session, tenant_id=tenant_id, run_id=run_id, lease_epoch=int(lease["lease_epoch"]),
            deadline_at=lease["deadline_at"], delay_seconds=round(interval * uniform(0.8, 1.2)),
            reconcile=bool(result.get("reconcile")),
        )
        return {**result, "run_status": status}
    target = _STATUS_TO_RUN.get(str(result.get("status") or ""))
    if target is not None:
        error_code = result.get("error_code")
        await WorkflowRunRepository("asset").finish(
            session,
            tenant_id=tenant_id,
            run_id=run_id,
            lease_epoch=int(lease["lease_epoch"]),
            status=target,
            from_status="running",
            error_code=(str(error_code)[:32] if error_code else None),
        )
        log.info(
            "run 已收尾",
            extra=log_extra(event_name=f"asset.run.{target}", operation_id=run_id),
        )
        # 收尾成功后再动钱（仿合规：先钉死结果，再结算/释放）
        await _bill_parse_outcome(
            ctx,
            tenant_id=tenant_id,
            run_id=run_id,
            reservation_id=task.get("points_reservation_id"),
            reserved=task.get("points_reserved"),
            succeeded=(target == "succeeded"),
        )
        result = {**result, "run_status": target}
    return result


# ---------------------------------------------------------------------------
# asset.compliance（`31 §13.6`）
# ---------------------------------------------------------------------------


def _hash_hex(value: Any) -> str:
    """``BINARY(32)`` / hex 字符串统一成小写 hex，用于校验冻结输入未漂移。"""
    if isinstance(value, (bytes, bytearray, memoryview)):
        return bytes(value).hex()
    return str(value or "").lower()


def _snapshot_of(raw: Any) -> dict[str, Any]:
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, (bytes, bytearray, memoryview)):
        raw = bytes(raw).decode("utf-8", "replace")
    if isinstance(raw, str) and raw.strip():
        parsed = json.loads(raw)
        if isinstance(parsed, dict):
            return parsed
    raise ValidationError(message="合规输入快照不是 JSON 对象，拒绝执行")


async def _read_compliance_input(
    session: Any, run: dict[str, Any], tenant_id: str, run_id: str
) -> tuple[dict[str, Any], str, str | None]:
    """读 ``compliance_input`` 冻结快照（id=run_id/revision=1/hash=input_hash）。"""
    row = (
        await session.execute(
            text(
                """
                SELECT step_id, input_snapshot, input_hash, revision,
                       business_node_id
                  FROM asset_workflow_step
                 WHERE tenant_id = :t AND run_id = :rid AND step_key = :sk
                   AND revision = :rev
                 LIMIT 1
                """
            ),
            {
                "t": tenant_id,
                "rid": run_id,
                "sk": _COMPLIANCE_STEP_KEY,
                "rev": _COMPLIANCE_REVISION,
            },
        )
    ).mappings().first()
    if row is None:
        raise NotFoundError(message=f"run {run_id} 没有 compliance_input 冻结快照")

    snapshot = _snapshot_of(row["input_snapshot"])
    run_hash = _hash_hex(run.get("input_hash"))
    step_hash = _hash_hex(row["input_hash"])
    snap_hash = _hash_hex(snapshot.get("input_hash"))
    if not run_hash or step_hash != run_hash or snap_hash != run_hash:
        raise ValidationError(message="合规输入快照 hash 与 run.input_hash 不一致，拒绝执行")

    kind = str(snapshot.get("kind") or "")
    if kind == "text":
        text_value = snapshot.get("text")
        if not isinstance(text_value, str) or not text_value:
            raise ValidationError(message="text 合规输入缺 text")
        if len(text_value) > 8000 or len(text_value.encode("utf-8")) > 32 * 1024:
            raise ValidationError(message="text 合规输入超过 8000 字符 / 32KiB")
    else:
        # `31:534` 素材/时间轴缺 probe/转写/帧证据要显式失败；这里没有可判定文本，
        # 用空串跑引擎会把「没有证据」变成 allow，绝不允许。
        raise ValidationError(
            message=f"compliance target kind={kind or '未知'} 缺可判定文本证据，不能执行合规判定"
        )

    if not run.get("library_id"):
        raise ValidationError(message="合规 run 缺 library_id，不能伪造归属")
    # 节点归属从权威父对象继承；run 没有时退回步骤快照（同一受理事务写入）。
    node_id = run.get("business_node_id") or row.get("business_node_id")
    # text_value 由这里校验后交给引擎；非 text 分支在上面已显式拒绝，不会靠
    # ``snapshot["text"]`` 的 KeyError 崩掉。
    return snapshot, text_value, (str(node_id) if node_id else None)


async def _banned_words_of(
    session: Any, tenant_id: str, brand_id: str | None
) -> BannedWords | None:
    """application 层等价读法：不 import api 层，避免反向依赖成环。"""
    if not brand_id:
        return None
    row = await BrandProfileRepository().get(
        session, tenant_id=tenant_id, brand_id=str(brand_id)
    )
    if row is None or row.get("deleted_at") is not None:
        return None
    raw = row.get("banned_words")
    if isinstance(raw, dict):
        zh = [str(w) for w in (raw.get("zh") or [])]
        en = [str(w) for w in (raw.get("en") or [])]
    elif isinstance(raw, list):
        zh, en = [str(w) for w in raw], []
    else:
        zh = en = []
    return BannedWords(zh=zh, en=en)


async def _brandvault_check(
    session: Any, *, tenant_id: str, brand_id: str | None, text: str
) -> BrandvaultCheckResult | None:
    """B06：调 brandvault 同步基础规则检查（`66` §2 B06：只能作为规则证据）。

    - 未配置 brandvault / 无 brand_id / 未同步出远端品牌 → ``None``（不产生 BV 检查）。
    - 配置了但调用失败/超时 → ``BrandvaultCheckResult(unavailable=True)``（引擎据此 needs_review）。
    - 成功 → 透传 compliance_score 与 violations 消息（不回显正文）。
    """
    if not brand_id:
        return None
    from sparkrise.common.config.settings import get_settings
    from sparkrise.common.contracts.errors import AppError
    from sparkrise.common.providers.brandvault import (
        BrandvaultClient,
        brandvault_config_problem,
    )

    settings = get_settings()
    if brandvault_config_problem(settings) is not None:
        return None
    namespace = str(getattr(settings, "brandvault_namespace_id", "") or "")
    if not namespace:
        return None
    row = (
        await session.execute(
            text(
                """
                SELECT bv_brand_id FROM asset_bv_brand_binding
                 WHERE tenant_id = :t AND namespace_id = :ns AND brand_id = :b
                 ORDER BY revision DESC
                 LIMIT 1
                """
            ),
            {"t": tenant_id, "ns": namespace, "b": brand_id},
        )
    ).mappings().first()
    if not row or not row.get("bv_brand_id"):
        return None
    try:
        client = BrandvaultClient(settings)
        result = await client.check_compliance(
            {"brand_id": str(row["bv_brand_id"]), "text": text}
        )
    except AppError:
        return BrandvaultCheckResult(unavailable=True)
    except Exception:  # noqa: BLE001 - BV 不可用不能阻断本地判定
        return BrandvaultCheckResult(unavailable=True)
    raw_violations = result.get("violations") or []
    messages: list[str] = []
    for v in raw_violations:
        if isinstance(v, str):
            messages.append(v)
        elif isinstance(v, dict):
            messages.append(
                str(v.get("message") or v.get("safe_message") or v.get("description") or v)
            )
        else:
            messages.append(str(v))
    score = result.get("compliance_score")
    return BrandvaultCheckResult(
        score=str(score) if score is not None else None,
        violations=messages,
    )


def _trace_id(envelope: Any) -> str:
    return str(
        getattr(envelope, "trace_id", None) or getattr(envelope, "task_id", "") or "-"
    )[:64]


async def _bill_compliance_outcome(
    ctx: Any,
    *,
    decision: str,
    tenant_id: str,
    run_id: str,
    snapshot: dict[str, Any],
) -> None:
    """按裁决结算或释放预约（``31:540``）。

    ## 只能在 CAS 收尾成功之后调用

    ``finish()`` 用 ``lease_epoch`` 做 CAS：租约冲突说明本次是陈旧 worker，
    结果不算数。先收尾再计费，才能保证「重复执行不会重复结算」。

    ## 任何计费失败都不许把结果搞丢

    `31:537` 要求「已确认 reject/needs_review 走失败不扣点/释放预约，**保结果可读**」。
    所以这里只记 ERROR 不抛：为了退点失败把一条已落库的合规结果变成异常，
    用户会既看不到结果、也不知道钱退没退。预约留在 ``reserved`` 时由
    ``runtime/scan_ports`` 按 TTL 回收，最终不会多收。
    """
    reservation_id = snapshot.get("points_reservation_id")
    reserved = snapshot.get("points_reserved")
    if not reservation_id or not isinstance(reserved, int) or reserved <= 0:
        # 缺价期受理的历史 run 没有预约，没什么可结（不猜金额）
        return
    ports = getattr(ctx, "ports", None)
    if ports is None:
        log.error(
            "点数端口未装配：合规预约无法收账（worker 须调 set_ports_factory）",
            extra=log_extra(
                event_name="asset.compliance.billing.no_ports", operation_id=run_id
            ),
        )
        return
    try:
        if decision == "allow":
            await ports.points.settle_points(
                tenant_id=tenant_id,
                reservation_id=str(reservation_id),
                actual_points=reserved,
            )
        else:
            await ports.points.release_points(
                tenant_id=tenant_id,
                reservation_id=str(reservation_id),
                reason=_RELEASE_REASONS.get(decision, "COMPLIANCE_NOT_CHARGED"),
            )
    except Exception as exc:  # noqa: BLE001 - 计费异常不能顶掉已完成的合规结果
        log.error(
            "合规结果已收尾但点数收账失败，需人工对账",
            extra=log_extra(
                event_name="asset.compliance.billing.failed",
                operation_id=run_id,
                error_type=type(exc).__name__,
            ),
        )


async def _bill_parse_outcome(
    ctx: Any,
    *,
    tenant_id: str,
    run_id: str,
    reservation_id: str | None,
    reserved: int | None,
    succeeded: bool,
) -> None:
    """解析收尾后结算/释放预约（66 BUG-10：付费解析费用控制）。

    只在 CAS 收尾成功之后调用（仿 ``_bill_compliance_outcome``）：
    成功 settle（actual=reserved），失败 release；预约 TTL 兜底，不抛。
    """
    if not reservation_id or not isinstance(reserved, int) or reserved <= 0:
        return
    ports = getattr(ctx, "ports", None)
    if ports is None:
        log.error(
            "点数端口未装配：解析预约无法收账（worker 须调 set_ports_factory）",
            extra=log_extra(
                event_name="asset.parse.billing.no_ports", operation_id=run_id
            ),
        )
        return
    try:
        if succeeded:
            await ports.points.settle_points(
                tenant_id=tenant_id,
                reservation_id=str(reservation_id),
                actual_points=reserved,
            )
        else:
            await ports.points.release_points(
                tenant_id=tenant_id,
                reservation_id=str(reservation_id),
                reason="ASSET_PARSE_NOT_CHARGED",
            )
    except Exception as exc:  # noqa: BLE001 - 计费异常不能顶掉已完成的解析结果
        log.error(
            "解析已收尾但点数收账失败，需人工对账",
            extra=log_extra(
                event_name="asset.parse.billing.failed",
                operation_id=run_id,
                error_type=type(exc).__name__,
            ),
        )


async def execute_asset_compliance_run(
    session: Any,
    run: dict[str, Any],
    envelope: Any,
    ctx: Any = None,
    *,
    lease: dict[str, Any],
) -> dict[str, Any]:
    """``asset.compliance``：读冻结输入 → 确定性合规 → 落审核记录 → 收尾。

    本轮只服务 text target：asset/timeline 缺跨模块 probe/转写/帧证据能力，
    受理端恒 409，待能力就绪后扩展；这里显式拒绝而非用空文本伪造 allow。
    """
    if str(run.get("run_type") or "") != _COMPLIANCE_RUN_TYPE:
        raise ValidationError(message=f"本执行器只服务 {_COMPLIANCE_RUN_TYPE} run")
    tenant_id = str(run["tenant_id"])
    run_id = str(run["run_id"])
    snapshot, text_value, node_id = await _read_compliance_input(
        session, run, tenant_id, run_id
    )
    if snapshot.get("kind") != "text" or not isinstance(text_value, str):
        raise ValidationError(
            message="本轮 runner 仅服务 text target；asset/timeline 待跨模块证据能力就绪后扩展"
        )
    if not node_id:
        raise ValidationError(message="合规输入缺 business_node_id，不能伪造归属")

    # 与受理事务冻结的 source_ref 逐字一致：compliance_input:id:revision:hash。
    source_ref = str(
        snapshot.get("source_ref")
        or f"compliance_input:{run_id}:1:{_hash_hex(run.get('input_hash'))}"
    )
    review = evaluate(
        ReviewInput(
            source_ref=source_ref,
            text=text_value,
            purpose=str(snapshot.get("purpose") or "publish")[:64],
            brand_id=(str(snapshot["brand_id"]) if snapshot.get("brand_id") else None),
            banned_words=await _banned_words_of(
                session, tenant_id, snapshot.get("brand_id")
            ),
            brandvault=await _brandvault_check(
                session,
                tenant_id=tenant_id,
                brand_id=(str(snapshot["brand_id"]) if snapshot.get("brand_id") else None),
                text=text_value,
            ),
            evaluated_at=datetime.now(UTC).isoformat(),
        )
    )
    status, error_code = _DECISION_TO_RUN[review.decision]
    audit_id = "audit_" + secrets.token_hex(12)

    # 先 CAS 收尾再写审核记录：租约冲突时不留孤儿 audit；两者在同一会话事务内提交。
    await WorkflowRunRepository("asset").finish(
        session,
        tenant_id=tenant_id,
        run_id=run_id,
        lease_epoch=int(lease["lease_epoch"]),
        status=status,
        result_ref=audit_id,
        error_code=error_code,
        from_status="running",
    )
    await session.execute(
        text(
            """
            INSERT INTO asset_audit_record (
                tenant_id, workspace_id, audit_id, library_id, target_type,
                target_id, modality, result, violations, compliance_score,
                created_at, updated_at, revision, target_revision,
                workflow_run_ref, rule_version, decision_hash, trace_id,
                business_node_id
            ) VALUES (
                :t, :ws, :aid, :lib, :ttype,
                :tid, :modality, :result, :violations, :score,
                :now, :now, 1, 1,
                :run_id, :rule_version, :decision_hash, :trace_id,
                :node
            )
            """
        ),
        {
            "t": tenant_id,
            "ws": run.get("workspace_id"),
            "aid": audit_id,
            "lib": str(run["library_id"]),
            # R2 裁决：零 ALTER，只在应用层写该值（26 模板枚举尚未含 compliance_input）
            "ttype": "compliance_input",
            "tid": run_id,
            "modality": "text",
            "result": _DECISION_TO_RESULT[review.decision],
            # 唯一的 JSON 列承载版本化存储信封，卡4 resolver 才能逐字段投影；
            # 视图内 violations 数组仍是 31:537 的 ≤100 分页。
            "violations": json.dumps(
                {"envelope": _VIEW_ENVELOPE, "view": review.model_dump(mode="json")},
                ensure_ascii=False,
                sort_keys=True,
            ),
            "score": (
                Decimal(review.compliance_score) if review.compliance_score else None
            ),
            "now": datetime.now(UTC),
            "run_id": run_id,
            "rule_version": f"banned_words@{RULE_VERSION}",
            "decision_hash": bytes.fromhex(review.decision_hash),
            "trace_id": _trace_id(envelope),
            "node": node_id,
        },
    )
    log.info(
        "合规 run 已收尾",
        extra=log_extra(
            event_name=f"asset.run.compliance.{status}", operation_id=run_id
        ),
    )
    # 收尾与 audit 都在上面的 finish(CAS) 之后；先提交把「结果可读」钉死，
    # 再动钱——计费在自己的 UoW 里提交，不能和本域事务混成一个。
    await session.commit()
    await _bill_compliance_outcome(
        ctx,
        decision=review.decision,
        tenant_id=tenant_id,
        run_id=run_id,
        snapshot=snapshot,
    )
    return {
        "run_id": run_id,
        "result_ref": audit_id,
        "decision": review.decision,
        "review": review.model_dump(mode="json"),
        "run_status": status,
        "error_code": error_code,
    }


# ---------------------------------------------------------------------------
# asset.export（AS-28 落地：读成品 → 渲染素材包 → 落对象存储 → 登记完成）
# ---------------------------------------------------------------------------

#: 导出目标存储注入点（与 plan/distribution 执行器同构）。
_STORAGE_FACTORY: Any = None
_STORAGE: ObjectStoragePort | None = None
_STORAGE_RESOLVED = False


def set_storage_factory(factory: Any) -> None:
    """注入导出对象存储工厂（**测试用**，必须在 reset 之后调用）。"""
    global _STORAGE_FACTORY, _STORAGE, _STORAGE_RESOLVED
    _STORAGE_FACTORY = factory
    _STORAGE = None
    _STORAGE_RESOLVED = False


def reset_storage_factory() -> None:
    global _STORAGE_FACTORY, _STORAGE, _STORAGE_RESOLVED
    _STORAGE_FACTORY = None
    _STORAGE = None
    _STORAGE_RESOLVED = False


def _export_storage() -> ObjectStoragePort:
    """取导出目标存储。拿不到就显式失败（导出的全部价值就是那个文件）。"""
    global _STORAGE, _STORAGE_RESOLVED
    if _STORAGE_RESOLVED and _STORAGE is not None:
        return _STORAGE
    _STORAGE_RESOLVED = True
    if _STORAGE_FACTORY is not None:
        _STORAGE = _STORAGE_FACTORY()
    else:
        _STORAGE = build_object_storage(get_settings())
    if _STORAGE is None:
        raise DependencyUnavailableError(
            message="对象存储不可用：导出无法产出文件（不写假产物）",
            reason=ReasonCode.DEPENDENCY_TIMEOUT,
        )
    return _STORAGE


async def _read_artifact_object(
    session: Any,
    settings: Any,
    *,
    tenant_id: str,
    object_id: Any,
    object_key: Any,
    label: str,
) -> dict[str, Any]:
    """读单个成品对象：manifest 校验 → location → select_storage → get_object。

    返回 ``{"filename": str, "content": bytes}``；任何一步失败抛异常（执行器
    交给 run_dispatch 落 retrying/dead，不产出半成品）。
    """
    from sparkrise.modules.asset.application.object_location import select_storage

    if not object_id or not object_key:
        raise ValidationError(message=f"导出{label}缺少对象引用")

    repo = ObjectManifestRepository()
    manifest = await repo.get(session, tenant_id=tenant_id, object_id=str(object_id))
    if manifest is None:
        raise ValidationError(message=f"导出{label}对象清单不存在")
    if manifest["status"] != "active":
        raise ValidationError(message=f"导出{label}对象清单未激活")
    if manifest["bucket_alias"] != "artifact":
        raise ValidationError(message=f"导出{label}对象不在成品桶")
    if manifest["object_key"] != object_key:
        raise ValidationError(message=f"导出{label}对象键不一致")
    location = await repo.location(session, manifest=manifest)
    if location is None:
        raise ValidationError(message=f"导出{label}对象缺少物理位置")

    storage = select_storage(settings, manifest["bucket_alias"], location)
    content = await storage.get_object(
        bucket=manifest["bucket_alias"], object_key=object_key
    )
    return {"filename": _basename(object_key), "content": content}


def _basename(object_key: Any) -> str:
    text = str(object_key)
    return text.rsplit("/", 1)[-1] if "/" in text else text


async def execute_asset_export_run(
    session: Any,
    run: dict[str, Any],
    envelope: Any,
    ctx: Any = None,
    *,
    lease: dict[str, Any],
) -> dict[str, Any]:
    """``asset.export``：读成品 → 渲染素材包 → 落对象存储 → 登记完成。

    ## 记录怎么找到

    AS-28 建记录时把 ``command_id`` 与 run 的 ``command_id`` 设为同一个幂等键，
    ``get_record_by_command_id`` 命中 ``uk (tenant_id, command_id)``。

    ## 只服务 source_service=distribution

    其它 source（如 products 的 docx/xlsx）本仓还没有渲染器，**显式失败**，
    不产出空文件冒充成功（与 plan ``execute_export_run`` 同口径）。
    """
    tenant_id = str(run["tenant_id"])
    run_id = str(run["run_id"])
    command_id = str(run.get("command_id") or "")
    if not command_id:
        raise NotFoundError(
            message=f"导出 run {run_id} 没有 command_id，无法定位导出记录"
        )

    exports = ExportRepository()
    record = await exports.get_record_by_command_id(
        session, tenant_id=tenant_id, command_id=command_id
    )
    if record is None:
        raise NotFoundError(
            message=(
                f"导出 run {run_id} 找不到对应的导出记录"
                f"（command_id={command_id}）；不产出无人认领的文件"
            )
        )

    source = dict(record.get("source_snapshot") or {})
    if str(source.get("source_service") or "") != "distribution":
        raise ValidationError(
            message=f"导出记录 source_service={source.get('source_service')!r} 本仓还没有渲染器"
        )
    artifact_id = str(record.get("artifact_id") or "")
    if not artifact_id:
        raise NotFoundError(
            message=f"导出记录 {record['record_id']} 缺少 artifact_id"
        )

    formats = record.get("formats") or []
    export_format = str(formats[0]) if formats else ""
    if not export_format:
        raise NotFoundError(message=f"导出记录 {record['record_id']} 缺少 formats")

    settings = get_settings()
    artifacts = ArtifactRepository()
    artifact = await artifacts.get(
        session, tenant_id=tenant_id, artifact_id=artifact_id
    )
    if artifact is None or artifact["deleted_at"] is not None:
        raise NotFoundError(message=f"成品 {artifact_id} 不存在，无法导出")
    if artifact["status"] != "ready" or artifact["archived"]:
        raise ValidationError(message="成品不是可导出状态（未就绪/已归档）")

    video = await _read_artifact_object(
        session,
        settings,
        tenant_id=tenant_id,
        object_id=artifact.get("object_id"),
        object_key=artifact.get("file_key"),
        label="视频",
    )
    cover = None
    if artifact.get("cover_key") and artifact.get("cover_object_id"):
        cover = await _read_artifact_object(
            session,
            settings,
            tenant_id=tenant_id,
            object_id=artifact.get("cover_object_id"),
            object_key=artifact.get("cover_key"),
            label="封面",
        )

    body, content_type, ext = render_publish_export(
        export_format=export_format,
        video=video,
        cover=cover,
        caption=None,
    )

    storage = _export_storage()
    object_key = build_object_key(
        bucket=EXPORT_FILE_BUCKET, tenant_id=tenant_id, ext=ext
    )
    await storage.put_object(
        bucket=EXPORT_FILE_BUCKET,
        object_key=object_key,
        body=body,
        content_type=content_type,
    )
    size_bytes = len(body)
    log.info(
        "素材包已写入对象存储",
        extra=log_extra(
            event_name="asset.export.stored",
            operation_id=run_id,
            safe_reason=f"{ext},{size_bytes}",
        ),
    )

    object_id = await ObjectManifestRepository().register(
        session,
        tenant_id=tenant_id,
        workspace_id=str(record["workspace_id"]),
        library_id=str(record["library_id"]),
        bucket_alias=EXPORT_FILE_BUCKET,
        object_key=object_key,
        purpose="export",
        owner_service="asset",
        size_bytes=size_bytes,
        mime=content_type,
        status="active",
    )
    await complete_export(
        session,
        tenant_id=tenant_id,
        record_id=str(record["record_id"]),
        file_key=object_key,
        size_bytes=size_bytes,
        object_id=object_id,
    )

    await WorkflowRunRepository("asset").finish(
        session,
        tenant_id=tenant_id,
        run_id=run_id,
        lease_epoch=int(lease["lease_epoch"]),
        status="succeeded",
        from_status="running",
        result_ref=object_key,
    )
    log.info(
        "导出 run 已收尾",
        extra=log_extra(event_name="asset.run.succeeded", operation_id=run_id),
    )
    return {
        "status": "succeeded",
        "run_status": "succeeded",
        "record_id": str(record["record_id"]),
        "object_key": object_key,
        "size_bytes": size_bytes,
        "export_format": export_format,
    }


__all__ = [
    "execute_asset_export_run",
    "execute_asset_compliance_run",
    "execute_asset_parse_run",
    "reset_storage_factory",
    "set_storage_factory",
]
