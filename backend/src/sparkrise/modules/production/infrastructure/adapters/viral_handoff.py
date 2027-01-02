"""``ViralHandoffPort`` 的本地适配器（production 侧唯一实现）。

`VR-05` 原本只往 ``viral_viral_video`` 插一行，**不建生产任务**：
于是 ``task_id`` 恒为 ``None``，``status_url`` 拿 ``vv_id`` 冒充 run。
本适配器把「交接」真正落到 production 域：**建 run + 建任务 + 冻结点数**。

## 三件事的顺序不能换

1. **run 先于任务**：``production_generate_task.workflow_run_id`` 有外键指
   向 ``production_workflow_run``（`db/ddl-DB-03.sql`）。
2. **冻结点数在提交前**：与 `PR-01` 同一口径——对外只可能出现
   「已冻结且任务存在」，不会出现「任务在跑但没冻结点数」。
3. **点数由 account 自己提交**（跨模块不共享 Session），
   本域提交失败时用 ``release_points`` 补偿；补偿也没做成的话，
   预约的 ``expires_at`` 到期后会被 control 回收
   （`runtime/scan_ports._expire_points_reservations`：先释放额度再标 expired）。

## 为什么 ``content_id`` 用 ``viral_id``

``production_generate_task.content_id`` 的注释是「规划域日历内容条目标识，
**跨服务时为逻辑引用**」（`db/ddl-DB-03.sql`）。viral 交接没有 plan 的
内容条目，所以这里落 viral 素材 ID 作为逻辑来源引用，真实来源在
``source_snapshot`` 里完整记录（viral_id / version_id / version_hash /
source_revision）。**不编造一个不存在的 content_item ID。**
"""

from __future__ import annotations

from decimal import Decimal
from typing import TYPE_CHECKING, Any

from sparkrise.common.contracts.errors import (
    DependencyUnavailableError,
    ReasonCode,
    ValidationError,
)
from sparkrise.common.db import session_scope
from sparkrise.common.workflow import WorkflowRunRepository
from sparkrise.modules.production.application.ports.viral_handoff import (
    HandoffQuote,
    HandoffTaskView,
)
from sparkrise.modules.production.infrastructure.persistence.repositories import (
    GenerateTaskRepository,
)

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncEngine

    from sparkrise.modules.account.application.ports.points import PointsPort

#: 交接产生的 run 类型（观测端点按 owner=production 解析）
RUN_TYPE = "production.viral_handoff"

#: viral 版本交接后的生成模式：版本里已有确认过的文案，走「脚本转视频」
DEFAULT_MODE = "script_to_video"


class ProductionViralHandoffAdapter:
    """经 production 自己的仓储建交接任务；点数经 account 的 ``PointsPort``。"""

    def __init__(
        self,
        engine: AsyncEngine,
        *,
        points: PointsPort | None = None,
    ) -> None:
        self._engine = engine
        self._points = points

    async def accept_viral_handoff(
        self,
        *,
        tenant_id: str,
        workspace_id: str,
        library_id: str,
        business_node_id: str,
        viral_id: str,
        version_id: str,
        version_hash: str,
        source_revision: int,
        quote: HandoffQuote,
        command_id: str,
        confirmed: bool,
    ) -> HandoffTaskView:
        if not confirmed:
            raise ValidationError(
                message="外发/生产需用户显式确认（confirmed=true）",
                reason=ReasonCode.VALIDATION_FAILED,
            )
        for name, value in (
            ("tenant_id", tenant_id),
            ("workspace_id", workspace_id),
            ("library_id", library_id),
            ("viral_id", viral_id),
            ("version_id", version_id),
            ("command_id", command_id),
        ):
            if not str(value).strip():
                raise ValidationError(
                    message=f"{name} 不能为空", reason=ReasonCode.VALIDATION_FAILED
                )
        if self._points is None:
            # 没装配点数端口就**不建任务**：建了就是「免费无限跑」，
            # 正是 VR-05/PR-01 之前的漏洞形态。
            raise DependencyUnavailableError(
                message=(
                    "点数端口未装配：交接生产会创建不冻结点数的任务，已拒绝"
                ),
                reason=ReasonCode.POLICY_MISSING,
            )

        runs = WorkflowRunRepository("production")
        tasks = GenerateTaskRepository()
        # run 的 command_id 列宽 150（`db/ddl-DB-03.sql`）
        run_key = f"viral-handoff:{command_id}"[:150]

        async with session_scope(self._engine) as db:
            run = await runs.start(
                db,
                tenant_id=tenant_id,
                run_type=RUN_TYPE,
                aggregate_type="viral_video",
                aggregate_id=version_id,
                aggregate_revision=max(int(source_revision), 1),
                command_id=run_key,
                input_payload={
                    "viral_id": viral_id,
                    "version_id": version_id,
                    "version_hash": version_hash,
                    "source_revision": int(source_revision),
                    "pricing_policy_id": quote.pricing_policy_id,
                    "quoted_points": quote.quoted_points,
                },
                max_steps=8,
                max_tokens=120_000,
                # 供应商现金由 ai 预算账单独管，这里不重复给额度
                max_cost=Decimal("0"),
                budget_currency="CNY",
                workspace_id=workspace_id,
                library_id=library_id,
                business_node_id=business_node_id,
            )

            task = await tasks.create(
                db,
                tenant_id=tenant_id,
                workspace_id=workspace_id,
                library_id=library_id,
                business_node_id=business_node_id,
                # 语义假设（需契约 owner 确认）：content_id 在契约里指 plan 的
                # 内容条目，但 viral 交接没有 plan 内容条目。DDL 注释允许
                # 「跨服务为逻辑引用」（db/ddl-DB-03.sql），故落 viral_id；
                # 真实来源全量记在下面的 source_snapshot。
                # 若将来 plan 要求 content_id 必须是真实 content_item，
                # 此处需改为先建占位内容条目。
                content_id=viral_id,
                mode=DEFAULT_MODE,
                workflow_run_id=str(run["run_id"]),
                idempotency_key=command_id,
                pricing_policy_id=quote.pricing_policy_id,
                script_snapshot={
                    "viral_version_id": version_id,
                    "version_hash": version_hash,
                },
                source_snapshot={
                    "source_kind": "viral",
                    "viral_id": viral_id,
                    "version_id": version_id,
                    "version_hash": version_hash,
                    "source_revision": int(source_revision),
                },
            )

            if task["idempotent"]:
                row = await tasks.get(
                    db, tenant_id=tenant_id, task_id=str(task["task_id"])
                )
                await db.commit()
                if row is None:  # pragma: no cover - 幂等命中必可读
                    raise ValidationError(
                        message="幂等命中但任务不可读，请重试",
                        reason=ReasonCode.UNIQUE_CONFLICT,
                    )
                return _view(row, run_id=str(row["workflow_run_id"]), created=False)

            reservation: Any = None
            try:
                if quote.quoted_points > 0:
                    reservation = await self._points.reserve_points(
                        tenant_id=tenant_id,
                        reserved_points=quote.quoted_points,
                        source_kind="production",
                        source_ref=str(run["run_id"]),
                        command_id=command_id[:150],
                        request_payload={
                            "source": "viral.handoff",
                            "viral_id": viral_id,
                            "version_id": version_id,
                            "version_hash": version_hash,
                            "points": quote.quoted_points,
                        },
                    )
                    await tasks.reserve_points(
                        db,
                        tenant_id=tenant_id,
                        task_id=str(task["task_id"]),
                        expected_revision=int(task["revision"]),
                        reservation_id=reservation.reservation_id,
                        reserved_points=quote.quoted_points,
                    )
                # 点数功能关闭（0 点报价）：不冻结，任务不写预约凭据，直接提交
                await db.commit()
            except Exception:
                # 本域没提交成 → 把刚冻结的点数还回去（best effort）
                if reservation is not None:
                    try:
                        await self._points.release_points(
                            tenant_id=tenant_id,
                            reservation_id=reservation.reservation_id,
                            reason="viral handoff 本域提交失败",
                        )
                    except Exception:  # noqa: BLE001 - 补偿失败留给 TTL 回收
                        pass
                raise

        row = {
            "task_id": str(task["task_id"]),
            "status": str(task["status"]),
            "cost_points": int(quote.quoted_points),
            "points_reservation_id": (
                reservation.reservation_id if reservation is not None else None
            ),
            "content_id": viral_id,
        }
        return _view(row, run_id=str(run["run_id"]), created=True)


def _view(row: dict, *, run_id: str, created: bool) -> HandoffTaskView:
    return HandoffTaskView(
        task_id=str(row["task_id"]),
        run_id=run_id,
        status=str(row["status"]),
        content_id=str(row.get("content_id") or row.get("task_id")),
        cost_points=int(row.get("cost_points") or 0),
        points_reservation_id=(
            None
            if row.get("points_reservation_id") is None
            else str(row["points_reservation_id"])
        ),
        created=created,
    )
