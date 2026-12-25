"""viral 的 run 执行器：``("viral", "viral_analyze")`` 从 ``queued`` 跑到终态。

`VR-01` 在同一个 UoW 里建 viral + 真实 workflow_run（``run_type="viral_analyze"``），
``common/run_dispatch.handle_run_dispatch`` 领到租约后把 run 交给本执行器。

## 输入从哪来

``run.aggregate_id`` 就是 ``viral_id``（受理时写入，不猜）。执行器经
``ViralRepository.get_source_material`` 读专用输入（含原文，仅本执行器可读）：

| 素材来源 | 文本来源 | 没有文本时 |
| --- | --- | --- |
| ``text`` | ``source_text`` 直接用 | 导入时已拒绝，不存在 |
| ``url`` | 本仓不做抓取/转写 | 不访问用户任意地址 → 显式失败（E7001 需补文案） |
| ``object``（``file``） | 本仓没有对象→文本端口 | 显式失败，不假成功 |

绝不拿 URL 让模型「凭标题猜结构」：错的结构会被下游改写直接使用，比没有更糟。

## 失败语义（不静默、不假成功）

- 缺可读文本：``handle_viral`` 走端口时抛 ``ValidationError``（adapter 的
  ``_extract_text`` 缺文本即拒绝）→ 确定性失败，run 收尾 ``failed`` +
  ``E7001``，**不写结构**；
- 端口未配置：``PortNotConfiguredError`` 原样上抛，由 ``handle_run_dispatch``
  走 retry/dead（部署缺口要可见、可重试）；
- 素材已拆解/已确认/仿写中：重复投递直接收敛 run ``succeeded``（幂等，不覆盖）。

依赖方向：本模块只 import 本模块实现与 ``common/``（runtime 反向由
``task_handlers.RUN_EXECUTOR_MAP`` 装配）。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from sparkrise.common.contracts.errors import ValidationError
from sparkrise.common.observability.logging import get_logger, log_extra
from sparkrise.common.workflow import WorkflowRunRepository
from sparkrise.modules.viral.application.tasks import handle_viral
from sparkrise.modules.viral.infrastructure.persistence.repositories import (
    ViralRepository,
)

log = get_logger("viral.run_executor")

RUN_TYPE_VIRAL_ANALYZE = "viral_analyze"

#: 已有结构结果的状态：重复投递直接收敛成功，不再覆盖结构
_ANALYZED = frozenset({"structured", "confirmed", "adapting", "adapted"})
#: 允许写入结构结果的状态（与 ``mark_structured`` 的 CAS 白名单一致）
_WRITABLE = frozenset({"imported", "structuring"})


@dataclass(frozen=True, slots=True)
class _InnerEnvelope:
    """``handle_viral`` 需要的最小信封（``scope`` + ``payload``）。"""

    scope: Any
    payload: dict[str, Any]


async def _finish(
    session: Any,
    *,
    tenant_id: str,
    run_id: str,
    lease: dict[str, Any],
    status: str,
    error_code: str | None = None,
    result_ref: str | None = None,
) -> None:
    """带租约 epoch 收尾 run（防陈旧 worker 覆盖）。"""
    await WorkflowRunRepository("viral").finish(
        session,
        tenant_id=tenant_id,
        run_id=run_id,
        lease_epoch=int(lease["lease_epoch"]),
        status=status,
        from_status="running",
        error_code=error_code,
        result_ref=result_ref,
    )


async def execute_viral_analyze_run(
    session: Any,
    run: dict[str, Any],
    envelope: Any,
    ctx: Any = None,
    *,
    lease: dict[str, Any],
) -> dict[str, Any]:
    """``viral_analyze``：取可读文本 → ``handle_viral`` 双版本守卫写结构 → 收尾 run。"""
    tenant_id = str(run["tenant_id"])
    run_id = str(run["run_id"])
    viral_id = str(run.get("aggregate_id") or "")
    repo = ViralRepository()
    viral = (
        await repo.get_source_material(session, tenant_id=tenant_id, viral_id=viral_id)
        if viral_id
        else None
    )
    if viral is None or viral.get("deleted_at") is not None:
        # 素材不存在或已软删：确定性失败，不建假结构
        await _finish(
            session,
            tenant_id=tenant_id,
            run_id=run_id,
            lease=lease,
            status="failed",
            error_code="E0004",
        )
        return {
            "run_id": run_id,
            "viral_id": viral_id,
            "run_status": "failed",
            "error_code": "E0004",
        }

    status = str(viral["status"])
    if status in _ANALYZED:
        # 重复投递：结构已经写过，run 收敛为成功即可（不改素材）
        await _finish(
            session,
            tenant_id=tenant_id,
            run_id=run_id,
            lease=lease,
            status="succeeded",
            result_ref=viral_id,
        )
        return {
            "run_id": run_id,
            "viral_id": viral_id,
            "status": status,
            "run_status": "succeeded",
            "unchanged": True,
        }
    if status not in _WRITABLE:
        await _finish(
            session,
            tenant_id=tenant_id,
            run_id=run_id,
            lease=lease,
            status="failed",
            error_code="E0005",
        )
        return {
            "run_id": run_id,
            "viral_id": viral_id,
            "status": status,
            "run_status": "failed",
            "error_code": "E0005",
        }

    text = str(viral.get("source_text") or "").strip()
    payload: dict[str, Any] = {"viral_id": viral_id}
    if text:
        payload["text"] = text

    try:
        result = await handle_viral(
            session, _InnerEnvelope(scope=envelope.scope, payload=payload)
        )
    except ValidationError as exc:
        # 只把"缺可读文本"当确定性失败（E7001 需补文案）；其它校验错误（如非法
        # 载荷/状态）应走通用失败重试，不被这里吞成同一码。
        if "可读文本" not in str(getattr(exc, "message", "") or exc):
            raise
        await _finish(
            session,
            tenant_id=tenant_id,
            run_id=run_id,
            lease=lease,
            status="failed",
            error_code="E7001",
        )
        log.info(
            "爆款拆解缺少可读文本（需补文案）",
            extra=log_extra(
                event_name="viral.analyze.no_text",
                operation_id=viral_id,
                safe_code="E7001",
            ),
        )
        return {
            "run_id": run_id,
            "viral_id": viral_id,
            "run_status": "failed",
            "error_code": "E7001",
            "reason": "missing_text",
        }

    await _finish(
        session,
        tenant_id=tenant_id,
        run_id=run_id,
        lease=lease,
        status="succeeded",
        result_ref=viral_id,
    )
    return {
        "run_id": run_id,
        "viral_id": viral_id,
        "status": str(result.get("status") or "structured"),
        "run_status": "succeeded",
    }


__all__ = ["RUN_TYPE_VIRAL_ANALYZE", "execute_viral_analyze_run"]
