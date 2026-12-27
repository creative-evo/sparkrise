"""production 队列的业务处理器（``production.generation`` / ``production.render``）。

## 两条队列共用一个任务行

``production_generate_task`` 是生成与渲染的**同一个业务任务**：
``progress`` 单调推进，``settle`` 结算并落 ``artifact``。

| 队列 | 推进什么 | 外部依赖 |
| --- | --- | --- |
| ``production.generation`` | ``advance_progress``（分镜/素材生成阶段） | ``CAP_PRODUCTION_GENERATE`` |
| ``production.render`` | ``advance_progress`` → 末段 ``settle`` | ``CAP_PRODUCTION_RENDER`` |

## 点数三段式的第三段：**真的扣点 / 真的退点**

前两段（报价 → 冻结）在 `PR-01` 路由里完成，冻结真账在 account 的
``account_points_reservation``。第三段原来只写生产侧的 ``cost_points``，
account 侧的冻结**没人结算**，只能等 TTL 过期释放——任务成功了用户白跑一次
（平台少收钱）。

现在：

| 时机 | 动作 | 幂等手段 |
| --- | --- | --- |
| ``settle`` 末段成功后 | ``PointsPort.settle_points``（按实际点数扣） | 预约状态机（``reserved`` → ``settled``） |
| 处理器异常 | ``PointsPort.release_points``（退全部冻结） | 同上（``reserved`` → ``released``） |

**顺序**：先提交生产侧真值，再扣点。反过来的话「已扣点但任务没落库」就是
多收客户的钱——本项目里多收比少收严重得多（少收至少可见、可对账）。

## 为什么结算必须走 settle 而不是直接 UPDATE

``settle`` 同时做四件事：写实际点数、写结算命令（幂等）、``status=ready``、
``finished_at``，并校验 ``last_run_version``（防重试后的旧 worker 覆盖）。
只 UPDATE status 会漏掉结算凭据，对账时查不到这笔消耗。
"""

from __future__ import annotations

import json
from typing import Any, Callable

from pydantic import BaseModel, ConfigDict, Field, field_validator

from sparkrise.common.contracts.errors import (
    ConflictError,
    DependencyUnavailableError,
    NotFoundError,
    ReasonCode,
    ValidationError,
)
from sparkrise.common.contracts.handler_context import HandlerContext
from sparkrise.common.external_ports import (
    CAP_PRODUCTION_GENERATE,
    CAP_PRODUCTION_RENDER,
    PortNotConfiguredError,
    await_result,
    get_port,
)
from sparkrise.common.jsoncol import json_dict, json_list
from sparkrise.common.observability.logging import get_logger, log_extra
from sparkrise.common.storage import (
    InMemoryObjectStorage,
    ObjectStoragePort,
    assert_safe_id_segment,
    build_object_storage,
)
from sparkrise.modules.production.infrastructure.persistence.repositories import (
    EditVersionRepository,
    GenerateTaskRepository,
    WorkflowStepRepository,
)

log = get_logger("production.tasks")

TASK_NAME_GENERATION = "sr.production.generation.batch"
TASK_NAME_RENDER = "sr.production.render.media"

#: 终态（重复投递直接返回）
_TERMINAL = frozenset({"ready", "failed", "cancelled"})

#: 分镜落库（UE-port-25）：对象桶 / 内容类型 / 步骤标识
SHOTS_BUCKET = "artifact"
SHOTS_CONTENT_TYPE = "application/json"
SHOTS_STEP_KEY = "generation"
#: 分镜 JSON 的 schema 版本。
#:
#: **本仓未定字面量**：`26` §JS-05 只规定了字段形状
#: （``schema_version`` + ``shots[{shot_id,text,duration_sec,resource_refs}]``），
#: 没给版本串；`deliverables/` 里既有的写法是 ``bootstrap-manifest.v1`` /
#: ``db-permission.v1`` / ``pipeline-resume.v1``（点分 + ``.v1``）。
#: 这里沿用同一形式，**暂用 ``shots.v1``**；若架构侧定了正式版本串，
#: 改这一个常量即可（同时会写进对象内的 ``schema_version``）。
SHOTS_STEP_VERSION = "shots.v1"

# ---------------------------------------------------------------------------
# 对象存储注入点（与 runtime.tasks.set_session_factory 同构）
# ---------------------------------------------------------------------------

_STORAGE_FACTORY: Callable[[], ObjectStoragePort | None] | None = None
_STORAGE: ObjectStoragePort | None = None
_STORAGE_RESOLVED = False


def set_storage_factory(factory: Callable[[], ObjectStoragePort | None]) -> None:
    """注入对象存储工厂（测试用）。**必须在 reset 之后才能重新注入**。"""
    global _STORAGE_FACTORY, _STORAGE, _STORAGE_RESOLVED
    _STORAGE_FACTORY = factory
    _STORAGE = None
    _STORAGE_RESOLVED = False


def reset_storage_factory() -> None:
    """清空注入点与缓存（每个用例前后各调一次）。"""
    global _STORAGE_FACTORY, _STORAGE, _STORAGE_RESOLVED
    _STORAGE_FACTORY = None
    _STORAGE = None
    _STORAGE_RESOLVED = False


def _resolve_storage() -> ObjectStoragePort | None:
    """取对象存储；**内存实现视作"没有持久存储"**（跨进程不可见）。

    与 ``ai`` 适配器同一取舍：把分镜写进内存实现再记 ``result_ref``，
    等于给数据库塞一个指向别的进程内存的引用——查询时 404 且无人知道原因。
    """
    global _STORAGE, _STORAGE_RESOLVED
    if _STORAGE_RESOLVED:
        return _STORAGE
    _STORAGE_RESOLVED = True
    if _STORAGE_FACTORY is not None:
        _STORAGE = _STORAGE_FACTORY()
        return _STORAGE
    try:
        from sparkrise.common.config.settings import get_settings

        candidate = build_object_storage(get_settings())
    except ValueError as exc:
        # Settings 强校验抛的 pydantic ValidationError ⊂ ValueError，语义就是"没配"；
        # 只有这一类维持 absent/no_storage，避免把真异常降级成一条 WARNING 的附加字段。
        log.warning(
            "对象存储未就绪，分镜不入库",
            extra=log_extra(
                event_name="production.shots.no_storage",
                error_type=type(exc).__name__,
            ),
        )
        _STORAGE = None
        return None
    except Exception as exc:  # noqa: BLE001 - 非预期异常不得归成"没配"
        # 密钥形态非法/endpoint 解析失败/boto 配置异常等：归成 no_storage 会让
        # 运维照"没配密钥"的方向排查、查错地方；ERROR + 独立事件名让 error_type 可见。
        log.error(
            "对象存储配置异常，分镜不入库",
            extra=log_extra(
                event_name="production.shots.storage.misconfigured",
                error_type=type(exc).__name__,
            ),
        )
        _STORAGE = None
        return None
    if isinstance(candidate, InMemoryObjectStorage):
        log.warning(
            "对象存储是内存实现（未配置密钥），分镜不入库",
            extra=log_extra(event_name="production.shots.memory_storage"),
        )
        _STORAGE = None
        return None
    _STORAGE = candidate
    return _STORAGE


def build_shots_key(*, tenant_id: str, task_id: str) -> str:
    """分镜对象键：``artifacts/{tenant}/production/generation/{task_id}/shots.json``。

    前缀必须是桶前缀（``artifacts``）且第二段是 tenant——``assert_owns_key``
    靠这个判断归属；两段都做路径穿越校验。
    """
    safe_tenant = assert_safe_id_segment(tenant_id, field="tenant_id")
    safe_task = assert_safe_id_segment(task_id, field="task_id")
    return f"artifacts/{safe_tenant}/production/generation/{safe_task}/shots.json"


class SettleInfo(BaseModel):
    """结算信息（渲染收尾时才需要）。"""

    model_config = ConfigDict(extra="forbid")

    actual_points: int = Field(ge=0)
    billing_command_id: str = Field(min_length=1, max_length=150)
    artifact_id: str | None = None
    output_key: str | None = None
    cover_key: str | None = None
    ai_label: bool = False


class StepResult(BaseModel):
    """一步推进的结果。``progress`` 必给；``settle`` 只在末段给。

    ## ``shots``（UE-port-22 缺口 3 / UE-port-25 的 production 侧）

    ``CAP_PRODUCTION_GENERATE`` 的产物是**分镜**（``shots``）。以前适配器
    校验完 ``shots`` 就把它们丢掉、只回 ``progress=100``，于是"生成完成"
    的任务在库里没有任何分镜。

    现在 ``shots`` 随结果返回、**严格校验**，并落库（不动 DDL）：

    ```
    shots JSON → put_object(artifact, artifacts/{tenant}/production/generation/{task}/shots.json)
               → production_workflow_step.result_ref = 该 key
    ```

    为什么是 ``production_workflow_step`` 而不是别的表：它本来就有
    ``step_key`` / ``step_version`` / ``input_hash`` 唯一键 +
    ``result_ref``（"已提交阶段的结果受控引用"），语义就是「这一步产出了什么」。
    ``output_key`` 是成片、``production_edit_version`` 是剪辑期时间轴、
    ``production_regen_shot`` 要求镜头已存在——三者都不能放"第一次生成的分镜"。

    **落库失败不判任务失败**（与 ai 侧同一取舍）：模型调用已经花了钱，
    为一次存储抖动把任务判失败 → 重试 = 再调一次模型。所以只记 warning
    并在返回值里带 ``shots_persisted=false``，让问题可见而不是静默。
    """

    model_config = ConfigDict(extra="forbid")

    progress: int = Field(ge=0, le=100)
    settle: SettleInfo | None = None
    #: 生成阶段的分镜（结构就位，未落库；见类 docstring）
    shots: list[dict[str, Any]] | None = None

    @field_validator("shots")
    @classmethod
    def _shots_are_objects(
        cls, value: list[dict[str, Any]] | None
    ) -> list[dict[str, Any]] | None:
        if value is None:
            return None
        if not value:
            raise ValueError("shots 不能是空数组；没有分镜请留 null")
        for index, shot in enumerate(value):
            if not isinstance(shot, dict):
                raise ValueError(f"shots[{index}] 必须是对象")
        return value


#: 客户端快照里**不得**影响出片计费 / 品牌 / 素材的键（服务端重新给出）
_UNTRUSTED_RENDER_KEYS = ("actual_points", "quoted_points", "brandvault_brand_id", "asset_refs", "_trusted")


async def trusted_render_snapshot(
    task: dict[str, Any], ctx: HandlerContext | None, *, tenant_id: str
) -> dict[str, Any]:
    """给声明 ``wants_trusted_snapshot`` 的端口（brandvault 出片）的输入快照。

    客户端快照（画幅、目标时长、渠道等展示参数）照旧透传；但**计费、品牌、素材**一律由服务端给，
    放在 ``_trusted`` 下：

    - ``cost_points`` ← 任务行（PR-01 冻结的点数）。客户端快照里的点数字段被删掉——
      否则填 ``actual_points=0`` 就是免费出片；
    - ``brand_id`` / ``asset_uids`` ← asset 模块按**本租户**解析（``RenderMediaPort``）。
      客户端的 ``brandvault_brand_id`` / ``sha256_hex`` 一律不用——否则能在别家素材库里挑镜头；
    - ``script_snapshot`` ← 任务行。

    其它端口（ffmpeg 渲染、LLM 生成）**不走这里**，收到的仍是原始 ``source_snapshot``，行为不变。
    """
    media = getattr(getattr(ctx, "ports", None), "render_media", None)
    if media is None:
        raise DependencyUnavailableError(
            message="出片需要素材解析端口（render_media）：worker 未装配跨模块端口",
            reason=ReasonCode.POLICY_MISSING,
        )
    client = json_dict(task.get("source_snapshot"), column="production_generate_task.source_snapshot")
    for key in _UNTRUSTED_RENDER_KEYS:
        client.pop(key, None)
    refs = json_list(task.get("asset_refs"), column="production_generate_task.asset_refs")
    asset_ids = [str(r["asset_id"]) for r in refs if isinstance(r, dict) and r.get("asset_id")]
    resolved = await media.resolve(
        tenant_id=tenant_id,
        library_id=task.get("library_id"),
        business_node_id=task.get("business_node_id"),
        asset_ids=asset_ids,
    )
    for key in ("ratio", "target_duration"):
        if client.get(key) in (None, "") and task.get(key) not in (None, ""):
            client[key] = task.get(key)
    client["_trusted"] = {
        "cost_points": int(task.get("cost_points") or 0),
        "brand_id": resolved["brand_id"],
        "asset_uids": list(resolved["asset_uids"]),
        "script_snapshot": json_dict(
            task.get("script_snapshot"), column="production_generate_task.script_snapshot"
        ),
    }
    return client


async def verify_render_sources(
    ctx: HandlerContext | None, *, tenant_id: str, produced: dict[str, Any]
) -> dict[str, Any]:
    """结算前复核：成片实际用到的素材在本系统仍存在且许可可用（无授权素材 0 条进成片）。

    brandvault 只知道同步那一刻的许可；之后在本系统撤销许可 / 删除素材它不知道，
    用 ``query`` 自动挑镜头时就可能挑到。不合格 → 抛 422，任务层照常「落失败、退点」。
    复核完把 ``shots`` 去掉：出片时间线已在出片凭证里，不覆盖生成阶段的分镜对象。
    """
    media = getattr(getattr(ctx, "ports", None), "render_media", None)
    if media is None:
        raise DependencyUnavailableError(
            message="出片结算前复核需要 render_media 端口", reason=ReasonCode.POLICY_MISSING
        )
    uids = [str(s.get("asset_uid")) for s in produced.get("shots") or [] if s.get("asset_uid")]
    if not uids or len(uids) != len(produced["shots"]):
        raise ValidationError(message="渲染时间线缺少素材来源", reason=ReasonCode.VALIDATION_FAILED)
    bad = await media.unusable(tenant_id=tenant_id, asset_uids=list(dict.fromkeys(uids)))
    if bad:
        raise ValidationError(
            message=f"成片用到的素材在本系统已删除或许可不可用（{', '.join(bad[:5])}），已拒绝结算",
            reason=ReasonCode.VALIDATION_FAILED,
            http_status=422,
        )
    return {**produced, "shots": None}


class ProductionPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    task_id: str
    progress: int | None = Field(default=None, ge=0, le=100)
    settle: SettleInfo | None = None
    #: 上游/重投直接给出的分镜（与 ``StepResult.shots`` 同语义）
    shots: list[dict[str, Any]] | None = None


async def call_production_port(
    port: Any,
    *,
    session: Any = None,
    task: dict[str, Any],
    ctx: HandlerContext | None,
    task_id: str,
    tenant_id: str,
    stage: str,
    payload: dict[str, Any] | None,
) -> Any:
    """调外部生产端口。声明 ``wants_trusted_snapshot`` 的端口拿服务端解析的输入并在结算前复核；
    其它端口拿原始 ``source_snapshot``（与接入 brandvault 前完全一致）。"""
    trusted = bool(getattr(port, "wants_trusted_snapshot", False))
    snapshot = (
        await trusted_render_snapshot(task, ctx, tenant_id=tenant_id)
        if trusted
        else task.get("source_snapshot")
    )
    kwargs: dict[str, Any] = {}
    if trusted:
        # brandvault 渲染：重投恢复（已持久化 BV 编辑 ID 只查单，submit 后立即持久化）。
        # 66 §28 / GAP-05：worker 崩溃后不重复 submit_edit。
        render_run_id = task.get("workflow_run_id")
        if render_run_id and session is not None:
            repo = EditVersionRepository()
            resume = await repo.get_brandvault_edit_id(
                session, tenant_id=tenant_id, render_run_id=str(render_run_id)
            )
            if resume:
                kwargs["resume_edit_id"] = resume

            async def _persist(bv_edit_id: str) -> None:
                await repo.set_brandvault_edit_id(
                    session,
                    tenant_id=tenant_id,
                    render_run_id=str(render_run_id),
                    brandvault_edit_id=bv_edit_id,
                )

            kwargs["persist_edit_id"] = _persist
    produced = await await_result(
        port(
            task_id=task_id,
            tenant_id=tenant_id,
            stage=stage,
            source_snapshot=snapshot,
            payload=payload,
            **kwargs,
        )
    )
    if trusted:
        produced = await verify_render_sources(ctx, tenant_id=tenant_id, produced=produced)
    return produced


async def _persist_shots(
    session: Any,
    *,
    tenant_id: str,
    task: dict[str, Any],
    task_id: str,
    shots: list[dict[str, Any]],
) -> dict[str, Any]:
    """把分镜写进对象存储，并提交一条 ``production_workflow_step``。

    **不 commit**：与进度推进同属一个事务（与 plan 侧同一原则：内容先、
    状态后，失败一起回滚）。

    返回 ``{"persisted": bool, "reason": str|None, "shots_ref": str|None}``；
    **不抛业务异常**——理由见 ``StepResult`` 的 docstring（模型已经花了钱）。
    """
    storage = _resolve_storage()
    if storage is None:
        return {"persisted": False, "reason": "no_storage", "shots_ref": None}

    run_id = task.get("workflow_run_id")
    if not run_id:
        # DDL 里 NOT NULL，真库不会出现；出现了也不该伪造一个 run
        return {"persisted": False, "reason": "no_run_id", "shots_ref": None}

    input_hash_hex = task.get("input_hash")
    if not isinstance(input_hash_hex, str) or len(input_hash_hex) != 64:
        return {"persisted": False, "reason": "bad_input_hash", "shots_ref": None}

    key = build_shots_key(tenant_id=tenant_id, task_id=task_id)
    body = json.dumps(
        {
            # `26` §JS-05：分镜 JSON 自身要带 schema_version，
            # 否则将来改形状时读不出"这是哪一版"
            "schema_version": SHOTS_STEP_VERSION,
            "task_id": task_id,
            "content_id": task.get("content_id"),
            "step_version": SHOTS_STEP_VERSION,
            "shots": shots,
        },
        ensure_ascii=False,
        sort_keys=True,
        default=str,
    ).encode("utf-8")

    try:
        await storage.put_object(
            bucket=SHOTS_BUCKET,
            object_key=key,
            body=body,
            content_type=SHOTS_CONTENT_TYPE,
        )
    except Exception as exc:  # noqa: BLE001 - 见 StepResult docstring 的取舍
        log.warning(
            "分镜写入对象存储失败（不重跑模型调用）",
            extra=log_extra(
                event_name="production.shots.persist_failed",
                operation_id=task_id,
                error_type=type(exc).__name__,
            ),
        )
        return {"persisted": False, "reason": "storage_failed", "shots_ref": None}

    step = await WorkflowStepRepository().commit_result(
        session,
        tenant_id=tenant_id,
        run_id=str(run_id),
        step_key=SHOTS_STEP_KEY,
        step_version=SHOTS_STEP_VERSION,
        input_hash=bytes.fromhex(input_hash_hex),
        result_ref=key,
        workspace_id=task.get("workspace_id"),
        library_id=task.get("library_id"),
        business_node_id=task.get("business_node_id"),
        model_version_id=task.get("model_version_id"),
        input_snapshot={"task_id": task_id, "shots_count": len(shots)},
    )
    return {
        "persisted": True,
        "reason": None,
        "shots_ref": key,
        "step_id": step["step_id"],
        "reused": bool(step.get("reused")),
    }


async def _advance(
    session: Any,
    *,
    tenant_id: str,
    task: dict[str, Any],
    task_id: str,
    step: StepResult,
) -> dict[str, Any]:
    """推进进度；末段带 settle 时一并结算。

    ``advance_progress`` 与 ``settle`` 都按 ``revision`` 递增，
    所以先记下当前 revision，两次更新之间手动 +1。
    """
    repo = GenerateTaskRepository()
    revision = int(task["revision"])
    run_version = int(task["last_run_version"])

    await repo.advance_progress(
        session,
        tenant_id=tenant_id,
        task_id=task_id,
        expected_revision=revision,
        expected_run_version=run_version,
        progress=step.progress,
    )
    revision += 1

    if step.settle is not None:
        s = step.settle
        await repo.settle(
            session,
            tenant_id=tenant_id,
            task_id=task_id,
            expected_revision=revision,
            expected_run_version=run_version,
            actual_points=s.actual_points,
            billing_command_id=s.billing_command_id,
            artifact_id=s.artifact_id,
            output_key=s.output_key,
            cover_key=s.cover_key,
            ai_label=s.ai_label,
        )
        revision += 1
        return {"task_id": task_id, "status": "ready", "progress": step.progress}

    return {"task_id": task_id, "progress": step.progress, "revision": revision}


async def _handle(
    session: Any,
    envelope: Any,
    *,
    task_name: str,
    capability: str,
    stage: str,
    ctx: HandlerContext | None = None,
) -> dict[str, Any]:
    tenant_id = envelope.scope.tenant_id
    payload = ProductionPayload.model_validate(envelope.payload)

    repo = GenerateTaskRepository()
    try:
        return await _handle_inner(
            session,
            envelope,
            repo=repo,
            payload=payload,
            tenant_id=tenant_id,
            task_name=task_name,
            capability=capability,
            stage=stage,
            ctx=ctx,
        )
    except Exception:
        # 任何一步失败都要**把冻结的点数退回去**（否则客户为失败付钱）。
        # 严格按「先提交失败状态、再退点」的次序：反过来的话退点成功而状态
        # 没落库，任务会停在 generating 且预约已释放，后续重试结算不到钱。
        await _release_on_failure(
            session, ctx, tenant_id=tenant_id, task_id=payload.task_id
        )
        raise


async def _handle_inner(
    session: Any,
    envelope: Any,
    *,
    repo: GenerateTaskRepository,
    payload: ProductionPayload,
    tenant_id: str,
    task_name: str,
    capability: str,
    stage: str,
    ctx: HandlerContext | None,
) -> dict[str, Any]:
    task = await repo.get(session, tenant_id=tenant_id, task_id=payload.task_id)
    if task is None:
        raise NotFoundError(message="生成任务不存在")
    if str(task["status"]) in _TERMINAL:
        return {"task_id": payload.task_id, "status": str(task["status"]), "unchanged": True}
    if str(task["status"]) != "generating":
        raise ConflictError(message=f"任务状态 {task['status']} 不允许推进")

    step: StepResult | None = None
    if payload.progress is not None:
        step = StepResult(
            progress=payload.progress, settle=payload.settle, shots=payload.shots
        )
    else:
        port = get_port(capability)
        if port is None:
            raise PortNotConfiguredError(capability, task_name=task_name)
        produced = await call_production_port(
            port,
            session=session,
            task=task,
            ctx=ctx,
            task_id=payload.task_id,
            tenant_id=tenant_id,
            stage=stage,
            payload=envelope.payload,
        )
        step = StepResult.model_validate(produced)

    if step.settle is not None and step.progress < 100:
        raise ValidationError(
            message="结算必须伴随 progress=100（未完成不能结算扣点）",
            reason=ReasonCode.VALIDATION_FAILED,
        )

    # **分镜先落库、再推进进度**：与 plan 侧同一原则（内容在前、状态在后），
    # 两步同事务，任何一步失败一起回滚。
    shots_info: dict[str, Any] | None = None
    if step.shots:
        shots_info = await _persist_shots(
            session,
            tenant_id=tenant_id,
            task=task,
            task_id=payload.task_id,
            shots=step.shots,
        )

    out = await _advance(
        session,
        tenant_id=tenant_id,
        task=task,
        task_id=payload.task_id,
        step=step,
    )
    if step.settle is not None:
        # 生产侧真值已写进本事务；**提交后**再扣点（见模块 docstring 的顺序理由）
        await _settle_points(
            session,
            ctx,
            tenant_id=tenant_id,
            task=task,
            actual_points=step.settle.actual_points,
        )
    if shots_info is not None:
        out["shots_persisted"] = bool(shots_info["persisted"])
        out["shots_count"] = len(step.shots or [])
        if shots_info["persisted"]:
            out["shots_ref"] = shots_info["shots_ref"]
        else:
            # 没落库必须可见：这是"生成完成但分镜只在日志/对象存储外"的缺口，
            # 用 warning 而不是 debug，运维才搜得到。
            out["shots_skip_reason"] = shots_info["reason"]
            log.warning(
                "生成返回了分镜但未落库",
                extra=log_extra(
                    event_name="production.shots.not_persisted",
                    operation_id=payload.task_id,
                    safe_reason=str(shots_info["reason"]),
                ),
            )

    log.info(
        f"{stage} 推进",
        extra=log_extra(
            event_name=f"production.{stage}.advanced",
            operation_id=payload.task_id,
        ),
    )
    return out


# ---------------------------------------------------------------------------
# 点数真账：结算（成功）/ 释放（失败）
# ---------------------------------------------------------------------------


async def _settle_points(
    session: Any,
    ctx: HandlerContext | None,
    *,
    tenant_id: str,
    task: dict[str, Any],
    actual_points: int,
) -> None:
    """任务成功后按**实际点数**结算 account 侧的冻结。

    ## 三种情况都不许静默

    | 情况 | 处理 |
    | --- | --- |
    | 没冻结过（``points_reservation_id`` 为空） | 记 warning 后跳过——本来就没钱可扣 |
    | 冻结过但端口未装配 | **抛 503**：不能假装扣了，也不能悄悄放过 |
    | 正常 | ``settle_points``（幂等：已结算/已释放直接返回） |
    """
    reservation_id = task.get("points_reservation_id")
    if not reservation_id:
        log.warning(
            "任务结算时没有点数冻结凭据（未冻结过？）",
            extra=log_extra(
                event_name="production.settle.no_reservation",
                operation_id=str(task.get("task_id")),
            ),
        )
        return

    ports = getattr(ctx, "ports", None)
    if ports is None:
        raise DependencyUnavailableError(
            message=(
                "点数端口未装配：已冻结的点数无法结算（worker 启动须调用 "
                "runtime.tasks.set_ports_factory）"
            ),
            reason=ReasonCode.POLICY_MISSING,
        )

    # 先提交生产侧真值，再扣点：**宁可少收（可见）也不能多收**
    commit = getattr(session, "commit", None)
    if commit is not None:
        await commit()
    await ports.points.settle_points(
        tenant_id=tenant_id,
        reservation_id=str(reservation_id),
        actual_points=int(actual_points),
    )


async def _release_on_failure(
    session: Any,
    ctx: HandlerContext | None,
    *,
    tenant_id: str,
    task_id: str,
) -> None:
    """处理器失败时把冻结退回去。**绝不掩盖原始异常**。

    次序：先把任务标 ``failed``（并清掉预扣凭据）提交，再退点。
    退点失败也只会让预约停在 ``reserved``——TTL 到期由 control 释放
    （``runtime/scan_ports._expire_points_reservations`` 先还额度再标 expired），
    客户不会永久损失点数。
    """
    repo = GenerateTaskRepository()
    try:
        fresh = await repo.get(session, tenant_id=tenant_id, task_id=task_id)
        if fresh is None or str(fresh["status"]) != "generating":
            return
        reservation_id = fresh.get("points_reservation_id")
        if not reservation_id:
            return  # 没冻结过，没什么可退
        await repo.fail(
            session,
            tenant_id=tenant_id,
            task_id=task_id,
            expected_revision=int(fresh["revision"]),
            expected_run_version=int(fresh["last_run_version"]),
            error_code="E3001",
            release_points=True,
        )
        commit = getattr(session, "commit", None)
        if commit is not None:
            await commit()
        ports = getattr(ctx, "ports", None)
        if ports is None:
            log.error(
                "点数端口未装配，失败任务的冻结只能等 TTL 回收",
                extra=log_extra(
                    event_name="production.release.no_port",
                    operation_id=task_id,
                ),
            )
            return
        await ports.points.release_points(
            tenant_id=tenant_id,
            reservation_id=str(reservation_id),
            reason="production 生成失败（E3001）",
        )
    except Exception as exc:  # noqa: BLE001 - 补偿失败不得覆盖原始异常
        log.error(
            "失败任务退点未完成（等 TTL 回收）",
            extra=log_extra(
                event_name="production.release.failed",
                operation_id=task_id,
            ),
        )
        log.debug("退点异常：%s", type(exc).__name__)


async def handle_generation(
    session: Any, envelope: Any, ctx: HandlerContext | None = None
) -> dict[str, Any]:
    """``production.generation``。"""
    return await _handle(
        session,
        envelope,
        task_name=TASK_NAME_GENERATION,
        capability=CAP_PRODUCTION_GENERATE,
        stage="generation",
        ctx=ctx,
    )


async def handle_render(
    session: Any, envelope: Any, ctx: HandlerContext | None = None
) -> dict[str, Any]:
    """``production.render``（末段可带 settle 一并结算）。"""
    return await _handle(
        session,
        envelope,
        task_name=TASK_NAME_RENDER,
        capability=CAP_PRODUCTION_RENDER,
        stage="render",
        ctx=ctx,
    )


__all__ = [
    "TASK_NAME_GENERATION",
    "TASK_NAME_RENDER",
    "ProductionPayload",
    "StepResult",
    "SettleInfo",
    "handle_generation",
    "handle_render",
]
