"""production 的 run 执行器：把「领到的 run」交给已有的任务处理器。

## 为什么需要这一层

``common/run_dispatch.handle_run_dispatch`` 只做**与模块无关**的契约动作
（领租约、记 attempt、写 RunStateChanged）。「``production.generate`` 这个 run
具体要干什么」只有本模块知道。

而本模块已有的业务入口是 ``application/tasks.py::handle_generation``，
它的载荷是 ``{"task_id": ...}``（队列消息来自路由层的 outbox 事件）。
run 派发事件带的是 ``run_id``，两者之间就差**一次 run → task 的解析**：

```
run_id → production_generate_task.workflow_run_id → task_id → handle_generation
```

``workflow_run_id`` 是建任务时就写死的（`PR-01` 路由同一事务里先建 run 再建任务），
所以这个解析是确定的一对一，不是猜。

## 为什么自己拼一个「信封」而不是 import ``runtime.tasks``

依赖方向 **runtime → modules**，模块不许反向 import runtime（`AGENTS.md`，
架构测试 ``TestRuntimeIndependence``）。``handle_*`` 只用到信封的
``scope`` 与 ``payload`` 两个字段，所以这里给一个最小替身，而不是把
``TaskEnvelopeV3`` 拉进模块层。

## 本文件登记了哪些 run_type

| run_type | 执行器 | 说明 |
| --- | --- | --- |
| ``production.generate`` | ``execute_generation_run`` | 生成段 |
| ``production.render`` | ``execute_render_run`` | 渲染段（``RUN_TYPE`` 尚无人建，先登记） |
| ``production.viral_handoff`` | ``execute_viral_handoff_run`` | viral 交接的生成任务 |
| ``production.render_confirm`` | ``execute_render_confirm_run`` | 确认渲染 → 实际出片（W4 唯一交接） |

**没有登记** ``production.regen_shot`` / ``production.audio_generate``：本仓只有建 run 的路由
（``api/routes/edits.py`` ``PR-07/08``），**没有**「重生成单个镜头 / 重生成音频」
的业务处理器。给它们写空执行器只会把空转从
``running`` 挪到 ``succeeded``（前端会显示「已渲染」而实际没有产物），
所以宁可不登记、让 ``run.dispatch.no_executor`` 的 WARNING 暴露这个缺口
（见 ``08`` 遗留问题）。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from sparkrise.common.contracts.errors import NotFoundError
from sparkrise.common.observability.logging import get_logger, log_extra
from sparkrise.common.workflow import WorkflowRunRepository
from sparkrise.modules.production.application.tasks import (
    handle_generation,
    handle_render,
)
from sparkrise.modules.production.infrastructure.persistence.repositories import (
    GenerateTaskRepository,
)

log = get_logger("production.run_executor")


@dataclass(frozen=True, slots=True)
class _InnerEnvelope:
    """``handle_*`` 需要的最小信封（``scope`` + ``payload``）。"""

    scope: Any
    payload: dict[str, Any]


async def _task_id_for_run(
    session: Any, *, tenant_id: str, run_id: str
) -> str:
    task = await GenerateTaskRepository().get_by_run_id(
        session, tenant_id=tenant_id, run_id=run_id
    )
    if task is None:
        raise NotFoundError(message=f"run {run_id} 对应的生成任务不存在")
    return str(task["task_id"])


async def _finish_if_done(
    session: Any,
    *,
    tenant_id: str,
    run_id: str,
    lease: dict[str, Any],
    result: dict[str, Any],
) -> dict[str, Any]:
    """业务任务到终态时把 run 一起收尾（``running → succeeded/failed``）。

    任务还在 ``generating``（``progress < 100``，没 settle）时**不收尾**：
    run 继续 ``running``，等下一次派发（渲染段）接着推进。
    ``03`` §3.1 允许 ``running → succeeded``（无产物/结算动作的 run 省掉
    ``finalizing`` 一跳，见 ``RUN_FINISH_SOURCES``）。

    ## 为什么 ``failed`` 也要在这里收尾

    重试时业务任务可能**已经是终态**（上一次尝试把任务标 ``failed`` 并退点，
    处理器于是返回 ``unchanged``）。这时若不给 run 收尾，run 会一直 ``running``
    等租约过期——「重试成功但 run 永远不结束」是另一种空转。
    """
    status = str(result.get("status") or "")
    if status == "ready":
        target = "succeeded"
    elif status == "failed":
        target = "failed"
    elif status == "cancelled":
        target = "cancelled"
    else:
        return result
    # ``E3001`` 与 ``GenerateTaskRepository.fail`` 写的错误码一致（业务失败）。
    # 处理器对「已经是终态」的任务只回 ``status``，不带 error_code，
    # 这里回落到同一个码，避免 run 落一个没有原因的 failed。
    error_code = result.get("error_code") or ("E3001" if target == "failed" else None)
    await WorkflowRunRepository("production").finish(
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
        extra=log_extra(
            event_name=f"production.run.{target}", operation_id=run_id
        ),
    )
    return {**result, "run_status": target}


async def execute_generation_run(
    session: Any,
    run: dict[str, Any],
    envelope: Any,
    ctx: Any = None,
    *,
    lease: dict[str, Any],
) -> dict[str, Any]:
    """``production.generate``：生成段（分镜/素材）。"""
    tenant_id = str(run["tenant_id"])
    run_id = str(run["run_id"])
    task_id = await _task_id_for_run(session, tenant_id=tenant_id, run_id=run_id)
    result = await handle_generation(
        session, _InnerEnvelope(scope=envelope.scope, payload={"task_id": task_id}), ctx
    )
    return await _finish_if_done(
        session, tenant_id=tenant_id, run_id=run_id, lease=lease, result=result
    )


async def execute_render_run(
    session: Any,
    run: dict[str, Any],
    envelope: Any,
    ctx: Any = None,
    *,
    lease: dict[str, Any],
) -> dict[str, Any]:
    """``production.render``：渲染段（末段带 settle 一并结算点数）。"""
    tenant_id = str(run["tenant_id"])
    run_id = str(run["run_id"])
    task_id = await _task_id_for_run(session, tenant_id=tenant_id, run_id=run_id)
    result = await handle_render(
        session, _InnerEnvelope(scope=envelope.scope, payload={"task_id": task_id}), ctx
    )
    return await _finish_if_done(
        session, tenant_id=tenant_id, run_id=run_id, lease=lease, result=result
    )


async def _task_id_for_edit(
    session: Any, *, tenant_id: str, edit_id: str, run: dict[str, Any]
) -> str:
    """按 ``edit_id`` 取该编辑版本的 ``task_id``（PR-06 run 的 aggregate_id 是 edit_id）。"""
    from sqlalchemy import text

    row = (
        await session.execute(
            text(
                "SELECT task_id,render_run_id,workspace_id,library_id,business_node_id,timeline_hash,status "
                "FROM production_edit_version"
                " WHERE tenant_id = :t AND edit_id = :eid LIMIT 1"
            ),
            {"t": tenant_id, "eid": edit_id},
        )
    ).mappings().first()
    if row is None or not row.get("task_id"):
        raise NotFoundError(message=f"编辑版本 {edit_id} 不存在或缺少 task_id")
    snapshot = run.get("scope_snapshot") or {}
    if (row["render_run_id"] != run["run_id"] or row["status"] not in {"rendering", "ready"}
            or any(run.get(k) != row[k] for k in ("workspace_id", "library_id", "business_node_id"))
            or row["task_id"] != snapshot.get("task_id") or not row["timeline_hash"]
            or bytes(row["timeline_hash"]).hex() != snapshot.get("timeline_hash")):
        raise ValueError("确认任务与当前编辑版本不一致")
    return str(row["task_id"])


async def execute_render_confirm_run(
    session: Any,
    run: dict[str, Any],
    envelope: Any,
    ctx: Any = None,
    *,
    lease: dict[str, Any],
) -> dict[str, Any]:
    """``production.render_confirm``：W4 唯一交接——确认渲染 → 实际渲染（``handle_render``）。

    PR-06 建 run 时 aggregate_id 写的是 ``edit_id``（见 edits.py ``confirm_edit_version``）。
    这里按 ``edit_id`` 查编辑版本拿到 ``task_id``，走既有的 ``production.render``
    处理器（``handle_render`` → ``CAP_PRODUCTION_RENDER`` 端口：配了 brandvault 时
    就是 ``BrandvaultRenderAdapter``），把「确认」推进到真实出片与结算。

    重复投递/重启：``handle_render`` 幂等（任务已终态直接 ``unchanged``），
    这里照常收尾 run。
    """
    tenant_id = str(run["tenant_id"])
    run_id = str(run["run_id"])
    edit_id = str(run.get("aggregate_id") or "")
    task_id = await _task_id_for_edit(session, tenant_id=tenant_id, edit_id=edit_id, run=run)
    result = await handle_render(
        session, _InnerEnvelope(scope=envelope.scope, payload={"task_id": task_id}), ctx
    )
    # W4 采纳：渲染完成（task ready）后把编辑版本置 ready 并登记 output_key
    # （66 §13.1「确认渲染 → 实际渲染的唯一交接 + 登记正式版本」）。
    if str(result.get("status") or "") == "ready":
        await _adopt_render(session, tenant_id=tenant_id, edit_id=edit_id, task_id=task_id, run=run)
    return await _finish_if_done(
        session, tenant_id=tenant_id, run_id=run_id, lease=lease, result=result
    )


async def _adopt_render(
    session: Any, *, tenant_id: str, edit_id: str, task_id: str, run: dict[str, Any]
) -> None:
    """把渲染完成的产物登记到编辑版本（``status=ready``，``output_key`` 落库）。

    幂等：编辑版本已是 ready 则不再改（CAS ``status IN ('editing','rendering')``）。
    """
    from sqlalchemy import text as _sql_text

    task_row = (
        await session.execute(
            _sql_text(
                "SELECT output_key, artifact_id FROM production_generate_task WHERE status='ready'"
                " AND tenant_id = :t AND task_id = :tid LIMIT 1"
            ),
            {"t": tenant_id, "tid": task_id},
        )
    ).mappings().first()
    output_key = str((task_row or {}).get("output_key") or "")
    if not output_key:
        raise NotFoundError(message="渲染任务缺少结果，不能完成采纳")
    edit_row = (
        await session.execute(
            _sql_text(
                "SELECT revision, last_run_version, status, output_key, artifact_id, render_run_id, "
                "timeline_hash, task_id FROM production_edit_version"
                " WHERE tenant_id = :t AND edit_id = :eid LIMIT 1"
            ),
            {"t": tenant_id, "eid": edit_id},
        )
    ).mappings().first()
    if (edit_row is None or edit_row["render_run_id"] != run["run_id"]
            or edit_row["task_id"] != task_id or not edit_row["timeline_hash"]
            or bytes(edit_row["timeline_hash"]).hex() != run["scope_snapshot"]["timeline_hash"]):
        raise NotFoundError(message="待采纳的编辑版本不存在")
    from sparkrise.modules.production.infrastructure.persistence.repositories import (
        EditVersionRepository,
    )

    artifact_id = task_row.get("artifact_id") or None
    if edit_row["status"] == "ready":
        if edit_row["output_key"] == output_key and edit_row["artifact_id"] == artifact_id:
            return
        raise ValueError("已采纳的产物与本次回执冲突")
    await EditVersionRepository().mark_ready(
        session,
        tenant_id=tenant_id,
        edit_id=edit_id,
        expected_revision=int(edit_row["revision"]),
        expected_run_version=int(edit_row.get("last_run_version") or 0),
        output_key=output_key,
        artifact_id=artifact_id,
    )


async def execute_viral_handoff_run(
    session: Any,
    run: dict[str, Any],
    envelope: Any,
    ctx: Any = None,
    *,
    lease: dict[str, Any],
) -> dict[str, Any]:
    """``production.viral_handoff``：viral 交接过来的生成任务（生成段）。

    交接适配器（``infrastructure/adapters/viral_handoff.py``）建的**也是**
    ``production_generate_task``，只是 ``content_id`` 落 viral 素材 ID、
    ``source_snapshot`` 记完整来源；所以业务动作与 ``production.generate``
    完全相同——用同一个 ``handle_generation``，不另写一套。
    """
    tenant_id = str(run["tenant_id"])
    run_id = str(run["run_id"])
    task_id = await _task_id_for_run(session, tenant_id=tenant_id, run_id=run_id)
    result = await handle_generation(
        session, _InnerEnvelope(scope=envelope.scope, payload={"task_id": task_id}), ctx
    )
    return await _finish_if_done(
        session, tenant_id=tenant_id, run_id=run_id, lease=lease, result=result
    )


__all__ = [
    "execute_generation_run",
    "execute_render_run",
    "execute_render_confirm_run",
    "execute_viral_handoff_run",
]
