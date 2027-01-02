"""asset 队列的业务处理器（``asset.parse`` / ``asset.index``）。

## 两个队列分别做什么

| 队列 | 任务名 | 真正做的事 |
| --- | --- | --- |
| ``asset.parse`` | ``sr.asset.parse.media`` | 推进 ``asset_parse_task`` 阶段，把文本切成 ``asset_chunk`` |
| ``asset.index`` | ``sr.asset.index.batch`` | 激活 ``asset_index_version``（蓝绿切换，先退役旧 active） |

## 解析为什么能"真做"

解析分三段，只有第一段需要外部能力：

```
取文本（ASR）        → 需要外部：CAP_ASSET_TRANSCRIBE
切块 + 落 chunk 表   → 本仓可做（ChunkRepository.bulk_create）
推进 parse_task 状态 → 本仓可做（ParseTaskRepository.advance）
```

所以：

- **payload 带 ``text``**（上游已转写好，如 .md/.csv 素材）→ 三段全做，
  ``status`` 从 ``parsing`` 变 ``ready``。
- **payload 不带 text 且未注册 ASR 端口** → 把任务标 ``failed``
  （``error_code=asr_not_configured``、``retryable=1``）并抛
  :class:`PortNotConfiguredError`。**不写空 chunk、不把状态推到 ready**——
  伪造一个"解析完成但没有内容"的素材比报错危险得多。

## 索引为什么不需要外部能力

``asset_index_version`` 的别名/物理集合分离把"切换"这件事做在库里：
应用只读 ``active_alias``，向量库那边的物理集合名由
``physical_collection`` 承载。所以激活就是一次 CAS 更新 + 退役旧版本，
本仓能完整实现。
"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict
from sqlalchemy import text

from sparkrise.common.contracts.errors import (
    ConflictError,
    NotFoundError,
    ReasonCode,
    ValidationError,
)
from sparkrise.common.external_ports import (
    CAP_ASSET_TRANSCRIBE,
    PortNotConfiguredError,
    await_result,
    get_port,
)
from sparkrise.common.observability.logging import get_logger, log_extra
from sparkrise.modules.asset.infrastructure.persistence.processing_repository import (
    ChunkRepository,
    IndexVersionRepository,
    ParseTaskRepository,
)

log = get_logger("asset.tasks")

TASK_NAME_PARSE = "sr.asset.parse.media"
TASK_NAME_INDEX = "sr.asset.index.batch"

#: 解析进度节点（stage → progress）
_PROGRESS_CHUNKING = 40
_PROGRESS_DONE = 100

#: BrandVault **确定性前置阻断**：调用未出站（或已被拒），重试安全，直接落明确终态，
#: 不再让任务永远停在 ``parsing``（run 会因 ``reconcile`` 进 ``unknown`` 不再重试）。
#: 值是 ``(error_code, retryable, degrade.brandvault_status, 给用户看的原因)``。
#: ``failed:*``（调用抛错、结果未知）**不在表内**——已出站未知禁止自动重发，仍走
#: ``unknown + reconcile`` 的保守路径（66 §24.2 GAP-05）。
_BV_BLOCK_REASONS: dict[str, tuple[str, bool, str, str]] = {
    "waiting_brand": ("bv_brand_unbound", True, "pending", "品牌尚未同步到 BrandVault，请先完成品牌同步后重试"),
    "blocked_license": ("bv_license_blocked", True, "blocked", "素材缺少有效的商业授权许可，请先登记/更新许可后重试"),
    "skipped:no_brand_profile": ("bv_no_brand_profile", True, "skipped", "素材所在业务节点没有品牌档案，请先建立品牌档案后重试"),
    "skipped:object_missing": ("bv_object_missing", False, "skipped", "素材对象清单缺失或未激活，请重新上传校验后再解析"),
    "skipped:version_missing": ("bv_version_missing", False, "skipped", "素材版本不存在（数据异常）"),
    "invalid_receipt": ("bv_invalid_receipt", False, "blocked", "BrandVault 受理回执校验失败，未建立解析任务"),
}


async def _apply_asset_outcome(
    session: Any, *, tenant_id: str, task: dict[str, Any], status: str, error_code: str | None
) -> None:
    """解析终态回写素材主档。只在任务自身 CAS 成功之后调用，避免陈旧 worker 改素材。"""
    from sparkrise.modules.asset.infrastructure.persistence.repositories import AssetRepository

    await AssetRepository().apply_parse_outcome(
        session,
        tenant_id=tenant_id,
        asset_id=str(task["asset_id"]),
        version_id=str(task.get("asset_version_id") or ""),
        status=status,
        error_code=error_code,
    )


class ParsePayload(BaseModel):
    """``asset.parse`` 载荷。

    ``text`` / ``index_version_id`` / ``embedding_model_version_id``
    都可选：不带 text 就必须有 ASR 端口，不带索引版本就只推进状态不落 chunk。
    """

    model_config = ConfigDict(extra="forbid")

    parse_id: str
    text: str | None = None
    index_version_id: str | None = None
    embedding_model_version_id: str | None = None
    chunk_chars: int = 500


class IndexPayload(BaseModel):
    """``asset.index`` 载荷。``expected_revision`` 缺省时从库里读。"""

    model_config = ConfigDict(extra="forbid")

    index_version_id: str
    expected_revision: int | None = None
    active_alias: str | None = None


def split_text(
    text_content: str, *, chunk_chars: int = 500, point_prefix: str | None = None
) -> list[dict[str, Any]]:
    """把长文本切成带动画/时间戳留空的分块。

    **按段落优先、超长再硬切**：段落边界切出来的块语义完整，
    硬切只用于单段超长（无换行的长句），避免出现"半句话"块。

    ``point_id`` 默认 ``pt_0001`` 形式（单文件内唯一）；**BUG-09**：共享索引里
    多个素材/版本共用一个 ``index_version_id``，如果都用 ``pt_0001`` 会撞唯一键
    ``uk_chunk_56717a0 (tenant, index_version_id, point_id)``。调用方传
    ``point_prefix``（含 asset_version_id）即可在共享索引下唯一，且同一版本
    重建时 point_id 稳定（幂等可恢复）。
    """
    if chunk_chars < 50:
        raise ValidationError(
            message="chunk_chars 必须 >= 50",
            reason=ReasonCode.VALIDATION_FAILED,
        )
    body = (text_content or "").strip()
    if not body:
        return []

    pieces: list[str] = []
    buf = ""
    for para in body.split("\n"):
        para = para.strip()
        if not para:
            continue
        if len(para) > chunk_chars:
            # 先冲掉累积，再把超长段硬切
            if buf:
                pieces.append(buf)
                buf = ""
            for i in range(0, len(para), chunk_chars):
                pieces.append(para[i : i + chunk_chars])
            continue
        if len(buf) + len(para) + 1 <= chunk_chars:
            buf = f"{buf}\n{para}" if buf else para
        else:
            pieces.append(buf)
            buf = para
    if buf:
        pieces.append(buf)

    prefix = point_prefix or "pt"
    return [
        {"point_id": f"{prefix}_{idx + 1:04d}", "text": p}
        for idx, p in enumerate(pieces)
        if p.strip()
    ]


async def _sync_to_brandvault(
    session: Any, *, tenant_id: str, asset_version_id: str | None, before_submit: Any
) -> dict[str, Any] | None:
    """只在明确配置时尝试摄入，已出站未知结果禁止重发。"""
    from sparkrise.common.config.settings import get_settings
    from sparkrise.common.providers.brandvault import BrandvaultClient, brandvault_config_problem

    settings = get_settings()
    if brandvault_config_problem(settings) is not None or not asset_version_id:
        return None
    from sparkrise.common.storage import build_object_storage
    from sparkrise.modules.asset.application.brandvault_sync import sync_version

    try:
        return await sync_version(
            session,
            client=BrandvaultClient(settings),
            storage=build_object_storage(settings),
            tenant_id=tenant_id,
            asset_version_id=str(asset_version_id),
            ttl_seconds=int(settings.brandvault_source_url_ttl_seconds),
            namespace=getattr(settings, "brandvault_namespace_id", ""),
            config=getattr(settings, "brandvault_config_version_id", ""),
            before_submit=before_submit, settings=settings,
        )
    except Exception as exc:  # AI 服务故障不能挡住素材入库
        log.warning(
            "素材同步失败，保留状态待核对",
            extra=log_extra(
                event_name="asset.brandvault.sync_failed",
                operation_id=str(asset_version_id),
                error_type=type(exc).__name__,
            ),
        )
        return {"brandvault": f"failed:{type(exc).__name__}"}


async def _brandvault_permission_ok(
    session: Any, *, tenant_id: str, asset_version_id: str
) -> bool:
    """W3 权限复查：按本系统现状确认版本仍存在、素材未删、许可仍可用。

    返回 False 时不采纳远端 ``done`` 结果（不把已撤权/已删素材的远端产物当本地证据）。
    """
    from datetime import UTC, datetime

    from sqlalchemy import text

    from sparkrise.modules.asset.application.brandvault_sync import effective_license

    row = (
        await session.execute(
            text(
                "SELECT v.version_id, a.asset_id, a.deleted_at, a.commercial, a.channels,"
                " a.auth_expire, a.rights_status"
                "  FROM asset_asset_version v JOIN asset_asset a"
                "    ON a.tenant_id = v.tenant_id AND a.asset_id = v.asset_id"
                " AND a.workspace_id = v.workspace_id AND a.library_id = v.library_id"
                " AND a.business_node_id = v.business_node_id"
                " WHERE v.tenant_id = :t AND v.version_id = :vid LIMIT 1"
            ),
            {"t": tenant_id, "vid": asset_version_id},
        )
    ).mappings().first()
    if row is None or row.get("deleted_at") is not None:
        return False
    lic_row = (
        await session.execute(
            text(
                "SELECT license_id, commercial, valid_from, valid_until, channels, status"
                "  FROM asset_asset_license"
                " WHERE tenant_id = :t AND asset_version_id = :vid"
                " ORDER BY license_version DESC LIMIT 1"
            ),
            {"t": tenant_id, "vid": asset_version_id},
        )
    ).mappings().first()
    lic = effective_license(dict(lic_row) if lic_row else None, dict(row))
    today = datetime.now(UTC).strftime("%Y-%m-%d")
    return bool(
        lic
        and lic.get("scope") == "commercial"
        and (lic.get("valid_until") or "9999-12-31") >= today
        and (lic.get("valid_from") or "0000-01-01") <= today
    )


async def _query_brandvault_task(
    *,
    task_id: str,
    asset_uid: str | None,
    receipt: dict[str, Any],
    session: Any = None,
    tenant_id: str = "",
    asset_version_id: str | None = None,
) -> dict[str, Any] | None:
    """W3：已知 ``brandvault_task_id`` 时**只查单**（B03 ``get_task``），绝不重新提交。

    返回要写进 ``degrade`` 的证据摘要（不含 URL/密钥）；未配置或失败返回 None。
    **权限复查**（66 §13.1 W3）：采纳远端 ``done`` 前按本系统现状复核版本仍存在、
    素材未删、许可仍可用——否则不把远端结果当本地可采纳证据。
    """
    from sparkrise.common.config.settings import get_settings
    from sparkrise.common.providers.brandvault import BrandvaultClient, brandvault_config_problem

    settings = get_settings()
    if brandvault_config_problem(settings) is not None:
        return None
    namespace = getattr(settings, "brandvault_namespace_id", "")
    config = getattr(settings, "brandvault_config_version_id", "")
    if (not namespace or namespace != receipt.get("brandvault_namespace")
            or not config or config != receipt.get("brandvault_config") or not asset_uid):
        return {"brandvault_status": "blocked", "brandvault_task_id": task_id}
    client = BrandvaultClient(settings)
    try:
        t = await client.get_task(task_id)
    except Exception as exc:  # 查单失败不阻塞本地解析
        log.warning(
            "brandvault 查单失败（保留原状态）",
            extra=log_extra(
                event_name="asset.brandvault.task_query_failed",
                operation_id=task_id,
                error_type=type(exc).__name__,
            ),
        )
        return None
    status = str(t.get("status") or "")
    out: dict[str, Any] = {"brandvault_status": status, "brandvault_task_id": task_id}
    if t.get("task_id") != task_id or (asset_uid and t.get("asset_uid") != asset_uid):
        return {"brandvault_status": "blocked", "brandvault_task_id": task_id}
    if status == "done" and asset_uid:
        stages = t.get("stages")
        expected = ("probe", "chunk", "transcribe", "tag", "embed", "compliance", "index")
        if (not isinstance(stages, list) or t.get("warnings") != []
                or tuple(step.get("name") for step in stages if isinstance(step, dict)) != expected
                or any(not isinstance(step, dict) or not step.get("name")
                       or step.get("status") not in {"done", "cached", "skipped"} for step in stages)):
            out["brandvault_status"] = "blocked"
            return out
        # W3 权限复查：本系统现状复核（版本存在 + 素材未删 + 许可可用）
        permitted = False
        if session is not None and asset_version_id:
            try:
                permitted = await _brandvault_permission_ok(
                    session, tenant_id=tenant_id, asset_version_id=asset_version_id
                )
            except Exception:  # noqa: BLE001 - 复查失败按不可采纳处理
                permitted = False
        if not permitted:
            from sparkrise.common.observability.signals import brandvault_adoption

            brandvault_adoption("permission_rejected")
            out["brandvault_adopted"] = False
            out["brandvault_permission_recheck"] = "failed"
            return out
        # B04：done 才回源取详情（不把远端字段当本地状态）
        try:
            a = await client.get_asset(asset_uid)
            from sparkrise.modules.asset.application.brandvault_sync import load_sync_inputs, effective_license, license_equivalent
            inputs = await load_sync_inputs(session, tenant_id=tenant_id, asset_version_id=asset_version_id)
            if not inputs or not inputs["brand"] or not inputs["manifest"] or not inputs["asset"]:
                return {**out, "brandvault_status": "blocked"}
            from sparkrise.modules.asset.application.brandvault_sync import confirmed_binding, asset_uid_for

            binding = await confirmed_binding(session, inputs=inputs, tenant_id=tenant_id,
                                              namespace=namespace, config=config)
            version = inputs["version"]
            if (not binding or binding["binding_id"] != receipt.get("brandvault_binding")
                    or inputs["brand"]["revision"] != receipt.get("brandvault_revision")
                    or asset_uid_for(version["sha256"]) != asset_uid):
                return {**out, "brandvault_status": "blocked"}
            license_now = effective_license(inputs["license"], inputs["asset"])
            if (a.get("status") != "ready" or a.get("asset_uid") != asset_uid
                    or a.get("brand_id") != inputs["brand"]["brand_id"]
                    or a.get("sha256") != bytes(version["sha256"]).hex()
                    or not license_now or not license_equivalent(a.get("license"), license_now)
                    or not isinstance(a.get("chunks"), list) or not a["chunks"]
                    or any(not isinstance(c, dict) or not isinstance(c.get("chunk_id"), str)
                           or not 0 < len(c["chunk_id"]) <= 255 for c in a["chunks"])
                    or len({c["chunk_id"] for c in a["chunks"]}) != len(a["chunks"])):
                return {**out, "brandvault_status": "blocked"}
            out["brandvault_asset_status"] = "ready"
            out["brandvault_adopted"] = True
            out["brandvault_verified_sha256"] = a["sha256"]
            out["brandvault_chunk_count"] = len(a["chunks"])
            out["brandvault_asset_resolution"] = (
                f"{a.get('width')}x{a.get('height')}" if a.get("width") and a.get("height") else None
            )
            out["brandvault_permission_recheck"] = "passed"
            from sparkrise.common.observability.signals import brandvault_adoption

            brandvault_adoption("adopted")
        except Exception:  # noqa: BLE001 - best effort
            pass
    if status == "failed":
        out["brandvault_error"] = "remote_failed"
    return out


async def handle_parse(session: Any, envelope: Any) -> dict[str, Any]:
    """推进一次素材解析（幂等：已是 ready 直接返回）。"""
    payload = ParsePayload.model_validate(envelope.payload)
    repo = ParseTaskRepository()

    task = await repo.get(session, tenant_id=envelope.scope.tenant_id, parse_id=payload.parse_id)
    if task is None:
        raise NotFoundError(message="解析任务不存在")
    if task["status"] == "ready":
        # 重复投递：任务本身不改行直接返回（幂等）；顺带补写素材主档，
        # 兼容「任务已 ready 但主档还停在 pending」的历史行（幂等更新不涨 revision）。
        await _apply_asset_outcome(
            session, tenant_id=envelope.scope.tenant_id, task=task, status="ready", error_code=None
        )
        return {"parse_id": payload.parse_id, "status": "ready", "unchanged": True}
    if task["status"] == "failed":
        raise ConflictError(message="解析任务已失败：需先重试（bump_run_version）再执行")

    # 配了 brandvault：若已有受理证据（degrade 里记了 brandvault_task_id），
    # **只按已知 ID 查单**（W3 / 66 §24.2 GAP-05），不重新提交 B02；
    # 否则首次受理并持久化证据。
    existing_degrade = task.get("degrade") or {}
    bv_task_id = str(existing_degrade.get("brandvault_task_id") or "").strip()
    if not bv_task_id and existing_degrade.get("brandvault_status") == "unknown":
        return {"parse_id": payload.parse_id, "status": "parsing", "index_status": "pending",
                "reconcile": True}
    revision = int(task["revision"])
    run_version = int(task["last_run_version"])

    async def reserve_submission() -> None:
        nonlocal revision
        await repo.save_degrade(
            session, tenant_id=envelope.scope.tenant_id, parse_id=payload.parse_id,
            expected_revision=revision, expected_run_version=run_version,
            degrade={**existing_degrade, "brandvault_status": "unknown"},
        )
        await session.commit()
        revision += 1

    if bv_task_id:
        brandvault = await _query_brandvault_task(
            task_id=bv_task_id, receipt=existing_degrade,
            asset_uid=str(existing_degrade.get("brandvault_asset_uid") or "") or None,
            session=session,
            tenant_id=envelope.scope.tenant_id,
            asset_version_id=task.get("asset_version_id") if isinstance(task, dict) else None,
        )
    else:
        brandvault = await _sync_to_brandvault(
            session, tenant_id=envelope.scope.tenant_id, asset_version_id=task.get("asset_version_id"),
            before_submit=reserve_submission,
        )

    text_content = payload.text
    degrade: dict[str, Any] = {}
    # BUG-08（66 §24.2）：若本任务已由 BV 摄入处理（accepted），**不并行触发
    # 本地 ASR**——两路同时转写既重复花钱又可能产出两套结果。此时本地只推进
    # 解析状态（远端 BV 负责镜头级解析）。
    if bv_task_id or brandvault is not None:
        evidence = {**existing_degrade, **(brandvault or {})}
        status = evidence.get("brandvault_status")
        block = (
            None
            if bv_task_id or not isinstance(brandvault, dict)
            else _BV_BLOCK_REASONS.get(str(brandvault.get("brandvault") or ""))
        )
        if block is not None:
            code, _retryable, bv_status, message = block
            evidence["brandvault_status"] = bv_status
            evidence["message"] = message
        elif not evidence.get("brandvault_task_id"):
            evidence["brandvault_status"] = (
                "pending" if evidence.get("brandvault") == "waiting_brand" else "unknown"
            )
        if evidence != existing_degrade:
            await repo.save_degrade(
                session, tenant_id=envelope.scope.tenant_id, parse_id=payload.parse_id,
                expected_revision=revision, expected_run_version=run_version, degrade=evidence,
            )
            if not bv_task_id and evidence.get("brandvault_task_id"):
                await session.commit()
            revision += 1
        if block is not None:
            code, retryable, _bv_status, _message = block
            await repo.fail(
                session, tenant_id=envelope.scope.tenant_id, parse_id=payload.parse_id,
                expected_revision=revision, expected_run_version=run_version,
                error_code=code, retryable=retryable, degrade=evidence,
            )
            await _apply_asset_outcome(
                session, tenant_id=envelope.scope.tenant_id, task=task,
                status="failed", error_code=code,
            )
            return {"parse_id": payload.parse_id, "status": "failed", "error_code": code}
        if status == "failed":
            await repo.fail(
                session, tenant_id=envelope.scope.tenant_id, parse_id=payload.parse_id,
                expected_revision=revision, expected_run_version=run_version,
                error_code="bv_failed", retryable=False, degrade=evidence,
            )
            await _apply_asset_outcome(
                session, tenant_id=envelope.scope.tenant_id, task=task,
                status="failed", error_code="bv_failed",
            )
            return {"parse_id": payload.parse_id, "status": "failed", "error_code": "bv_failed"}
        if not (brandvault and status == "done"
                and brandvault.get("brandvault_permission_recheck") == "passed"
                and brandvault.get("brandvault_adopted") is True):
            return {"parse_id": payload.parse_id, "status": "parsing", "index_status": "pending",
                    "reconcile": evidence.get("brandvault_status") in {"unknown", "blocked", "done"}}
        text_content = text_content or ""
    if text_content is None:
        port = get_port(CAP_ASSET_TRANSCRIBE)
        if port is None:
            # 先记失败（可重试），再抛——库里有据可查，不吞
            await repo.fail(
                session,
                tenant_id=envelope.scope.tenant_id,
                parse_id=payload.parse_id,
                expected_revision=revision,
                expected_run_version=run_version,
                error_code="asr_not_configured",
                retryable=True,
                degrade={"transcribing": "asr_not_configured"},
            )
            await _apply_asset_outcome(
                session, tenant_id=envelope.scope.tenant_id, task=task,
                status="failed", error_code="asr_not_configured",
            )
            raise PortNotConfiguredError(CAP_ASSET_TRANSCRIBE, task_name=TASK_NAME_PARSE)

        port_result = await await_result(
            port(
                asset_id=task["asset_id"],
                asset_version_id=task["asset_version_id"],
                payload={**envelope.payload, "_tenant_id": envelope.scope.tenant_id},
            )
        )
        if isinstance(port_result, dict):
            text_content = port_result.get("text")
            degrade = dict(port_result.get("degrade") or {})
        else:
            text_content = port_result
        if not text_content or not str(text_content).strip():
            await repo.fail(
                session,
                tenant_id=envelope.scope.tenant_id,
                parse_id=payload.parse_id,
                expected_revision=revision,
                expected_run_version=run_version,
                error_code="transcript_empty",
                retryable=False,
                degrade={**degrade, "transcribing": "empty"},
            )
            await _apply_asset_outcome(
                session, tenant_id=envelope.scope.tenant_id, task=task,
                status="failed", error_code="transcript_empty",
            )
            raise ValidationError(
                message="转写结果为空：无法分块（已标记不可重试）",
                reason=ReasonCode.VALIDATION_FAILED,
            )

    # ---- 阶段 1：进入 chunking ----
    await repo.advance(
        session,
        tenant_id=envelope.scope.tenant_id,
        parse_id=payload.parse_id,
        expected_revision=revision,
        expected_run_version=run_version,
        stage="chunking",
        progress=_PROGRESS_CHUNKING,
        status="parsing",
    )
    revision += 1

    # BUG-09：point_id 用 asset_version_id 做前缀——共享索引里多个素材/版本
    # 共用一个 index_version_id，若都从 pt_0001 起会撞唯一键；同版本重建
    # point_id 稳定，可幂等恢复。
    _prefix = f"pt_{task['asset_version_id'] or task['asset_id']}"
    chunks = split_text(str(text_content), chunk_chars=payload.chunk_chars, point_prefix=_prefix)

    # ---- 阶段 2：落 chunk（需要索引版本；没有就只推进状态）----
    written = 0
    if payload.index_version_id and payload.embedding_model_version_id and chunks:
        written = await ChunkRepository().bulk_create(
            session,
            tenant_id=envelope.scope.tenant_id,
            workspace_id=task["workspace_id"],
            library_id=task["library_id"],
            business_node_id=task["business_node_id"],
            index_version_id=payload.index_version_id,
            embedding_model_version_id=payload.embedding_model_version_id,
            source_type="asset",
            chunks=chunks,
            asset_uid=task["asset_id"],
            asset_version_id=task["asset_version_id"],
        )

    # ---- 阶段 3：完成 ----
    # BUG-09：**可检索** 只有「真写进了分块」才声明 ready；缺索引/模型版本、
    # 空分块、或 BV 委派导致本地无文本（written=0）→ index_status=pending
    # （解析 status=ready 只代表解析完成，不等于可检索）。
    await repo.advance(
        session,
        tenant_id=envelope.scope.tenant_id,
        parse_id=payload.parse_id,
        expected_revision=revision,
        expected_run_version=run_version,
        stage="done",
        progress=_PROGRESS_DONE,
        status="ready",
        index_status="ready" if written else "pending",
    )
    revision += 1

    # W3：把 BV 证据（task_id / asset_uid / 查单状态）持久化到 degrade—
    # 下次执行凭已知 ID 只查单不重新提交（66 §24.2 GAP-05）。
    if isinstance(brandvault, dict):
        evidence = {
            **{k: v for k, v in existing_degrade.items() if str(k).startswith("brandvault")},
            **{k: v for k, v in brandvault.items() if str(k).startswith("brandvault")},
        }
        if any(k != "brandvault" for k in evidence) or evidence.get("brandvault") == "accepted":
            await repo.save_degrade(
                session,
                tenant_id=envelope.scope.tenant_id,
                parse_id=payload.parse_id,
                expected_revision=revision,
                expected_run_version=run_version,
                degrade={**existing_degrade, **evidence},
            )

    # 素材主档随解析终态推进：ready 且清掉上一次失败的错误码（index_status 独立，不影响主档）。
    await _apply_asset_outcome(
        session, tenant_id=envelope.scope.tenant_id, task=task, status="ready", error_code=None
    )

    log.info(
        "素材解析完成",
        extra=log_extra(
            event_name="asset.parse.done",
            operation_id=payload.parse_id,
            safe_reason=f"chunks={written}",
        ),
    )
    out: dict[str, Any] = {
        "parse_id": payload.parse_id,
        "status": "ready",
        "chunks": written,
        "stage": "done",
        # BUG-09：可检索是独立事实，只有真的写进了分块才算
        "searchable": bool(written),
        "index_status": "ready" if written else "pending",
    }
    if brandvault is not None:
        out["brandvault"] = brandvault
    return out


async def handle_index(session: Any, envelope: Any) -> dict[str, Any]:
    """激活索引版本（蓝绿切换）。

    真实动作在 ``IndexVersionRepository.activate``：先退役同作用域旧
    active（避免撞唯一键），再置目标为 active 并写 ``active_alias``。
    """
    payload = IndexPayload.model_validate(envelope.payload)

    expected_revision = payload.expected_revision
    if expected_revision is None:
        # 没有 getter：直接读 revision（本模块自己的表）
        row = (
            await session.execute(
                text(
                    "SELECT revision FROM asset_index_version"
                    " WHERE tenant_id = :t AND index_version_id = :ivid"
                    " LIMIT 1"
                ),
                {"t": envelope.scope.tenant_id, "ivid": payload.index_version_id},
            )
        ).mappings().first()
        if row is None:
            raise NotFoundError(message="索引版本不存在")
        expected_revision = int(row["revision"])

    await IndexVersionRepository().activate(
        session,
        tenant_id=envelope.scope.tenant_id,
        index_version_id=payload.index_version_id,
        expected_revision=expected_revision,
        active_alias=payload.active_alias,
    )
    return {"index_version_id": payload.index_version_id, "status": "active"}


async def handle(session: Any, envelope: Any) -> dict[str, Any]:
    """默认入口（等价 ``handle_parse``）。

    装配时按队列显式指到 ``handle_parse`` / ``handle_index``；
    保留本函数只为「一个模块一个入口」的可读性。
    """
    return await handle_parse(session, envelope)


__all__ = [
    "TASK_NAME_PARSE",
    "TASK_NAME_INDEX",
    "ParsePayload",
    "IndexPayload",
    "split_text",
    "handle_parse",
    "handle_index",
    "handle",
]
