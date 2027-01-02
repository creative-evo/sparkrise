"""``PointsPort`` 的本地适配器（account 侧唯一实现）。

调用方（production / viral 交接等）只依赖
``modules/account/application/ports/points.py`` 的 Protocol；
真实实现住在本文件，用 account 自己的仓储与 UoW。

## 为什么每步都开自己的 UoW

`AGENTS.md` 禁止跨模块共享 Session；`25` §20.1「多个 owner 不是一个事务」。
所以这里 **不接收调用方的 session**：每次 ``reserve_points`` /
``settle_points`` / ``release_points`` 各自 ``session_scope(engine)``，
提交后调用方拿到的就是一条已落库的预约。

调用方如果在本域事务里失败，必须调用 ``release_points`` 补偿；
即使补偿也没做成，``runtime/scan_ports._expire_points_reservations``
会在 ``expires_at`` 到期后**先释放额度再标 expired**，不会永久占用。

## 为什么 CAS 冲突要「重开事务」而不是「原地重试」

MySQL 默认 REPEATABLE READ：同一事务里重新 ``SELECT`` 拿到的是同一份快照，
revision 还是旧的，原地 continue 只会再失败一次。所以重试循环包在
整个 UoW 外面——每次尝试都是一次新的 ``session_scope``。
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from sqlalchemy.exc import SQLAlchemyError

from sparkrise.common.contracts.errors import (
    ConflictError,
    InsufficientBudgetError,
    PointsFeatureDisabledError,
    PointsInsufficientError,
    NotFoundError,
    ReasonCode,
    ValidationError,
)
from sparkrise.common.db import session_scope
from sparkrise.common.observability.logging import get_logger, log_extra
from sparkrise.modules.account.application.ports.points import (
    PointsReservationView,
)
from sparkrise.modules.account.infrastructure.persistence.billing_repositories import (
    PointsAccountRepository,
    PointsReservationRepository,
)

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncEngine

log = get_logger("account.points_port")

#: CAS 冲突时的最大重开事务次数（正常并发下 2 次足够）
_MAX_ATTEMPTS = 3

#: 点数账户的默认口径：**租户级**
#:
#: `tenant_provisioning` 开通时就建了这一条（`initial_points=0`），
#: 充值/报价也都读它。workspace 级账户留给「按工作空间限额」的未来配置，
#: 现在不解析它——不臆造一条不存在的账户。
DEFAULT_SCOPE_KIND = "tenant"


def points_enabled() -> bool:
    """点数功能总开关（``SPARKRISE_POINTS_ENABLED``，默认关闭）。

    全部「点数收费入口」共用这一判定：关闭时调用方不再调 ``reserve_points``
    / ``resolve_action_price`` 这类计费动作，只读的报价与账户查询照常可用。
    """
    from sparkrise.common.config.settings import get_settings

    return bool(getattr(get_settings(), "points_enabled", False))


class AccountPointsPort:
    """用 account 自己的仓储实现 ``PointsPort``。"""

    def __init__(self, engine: AsyncEngine) -> None:
        self._engine = engine

    # ---------------- 冻结 ----------------

    async def reserve_points(
        self,
        *,
        tenant_id: str,
        reserved_points: int,
        source_kind: str,
        source_ref: str,
        command_id: str,
        request_payload: dict | None = None,
        points_account_id: str | None = None,
        ttl_seconds: int = 900,
    ) -> PointsReservationView:
        """冻结点数。**余额不足抛 ``PointsInsufficientError``（E3002 / 409）**。

        E3002 是「客户点数不足」，不是 E0005「AI 供应商现金预算超限」——
        契约 `03` §5 明确区分，前端据错误码给不同指引（充值 vs 稍后重试）。
        点数功能关闭时直接抛 ``PointsFeatureDisabledError``（503 E0011），
        不允许调用方静默跳过冻结。
        """
        if not points_enabled():
            raise PointsFeatureDisabledError()
        amount = _positive_points(reserved_points, field="reserved_points")
        if not source_kind.strip():
            raise ValidationError(
                message="source_kind 不能为空", reason=ReasonCode.VALIDATION_FAILED
            )
        if not source_ref.strip():
            raise ValidationError(
                message="source_ref 不能为空", reason=ReasonCode.VALIDATION_FAILED
            )
        if not command_id.strip():
            raise ValidationError(
                message="command_id 不能为空", reason=ReasonCode.VALIDATION_FAILED
            )

        async def _attempt() -> PointsReservationView:
            return await self._reserve_once(
                tenant_id=tenant_id,
                amount=amount,
                source_kind=source_kind.strip(),
                source_ref=source_ref.strip(),
                command_id=command_id.strip(),
                request_payload=request_payload,
                points_account_id=points_account_id,
                ttl_seconds=ttl_seconds,
            )

        return await _retry_on_revision_conflict(_attempt)

    async def _reserve_once(
        self,
        *,
        tenant_id: str,
        amount: int,
        source_kind: str,
        source_ref: str,
        command_id: str,
        request_payload: dict | None,
        points_account_id: str | None,
        ttl_seconds: int,
    ) -> PointsReservationView:
        accounts = PointsAccountRepository()
        reservations = PointsReservationRepository()

        async with session_scope(self._engine) as db:
            acct = await accounts.get_or_create(
                db,
                tenant_id=tenant_id,
                scope_kind=DEFAULT_SCOPE_KIND,
                scope_key=tenant_id,
            )
            paid = str(acct["points_account_id"])
            if points_account_id is not None and points_account_id != paid:
                # 只接受本租户的默认账户：别家/不存在的 ID 一律拒绝，
                # 不区分原因（避免把「有没有这个账户」变成探测面）。
                snap = await accounts.snapshot(
                    db, tenant_id=tenant_id, points_account_id=points_account_id
                )
                if snap is None:
                    raise NotFoundError(message="积分账户不存在")
                paid = points_account_id

            created = await reservations.create(
                db,
                tenant_id=tenant_id,
                points_account_id=paid,
                owner_service=source_kind,
                owner_run_id=source_ref,
                command_id=command_id[:150],
                request_payload=request_payload
                or {
                    "source_kind": source_kind,
                    "source_ref": source_ref,
                    "points": amount,
                },
                reserved_points=amount,
                ttl_seconds=ttl_seconds,
            )
            rid = str(created["reservation_id"])
            if created.get("reused"):
                # 同一 run / 同一命令重复冻结：**不再扣**，返回原预约
                row = await reservations.get(
                    db, tenant_id=tenant_id, reservation_id=rid
                )
                await db.commit()
                if row is None:
                    raise NotFoundError(message="点数预约不存在")
                return _view(row, reused=True)

            snap = await accounts.snapshot(
                db, tenant_id=tenant_id, points_account_id=paid
            )
            if snap is None:
                raise NotFoundError(message="积分账户不存在")
            try:
                await accounts.reserve_points(
                    db,
                    tenant_id=tenant_id,
                    points_account_id=paid,
                    points=amount,
                    expected_revision=int(snap["revision"]),
                )
            except ConflictError as exc:
                if exc.data.reason == ReasonCode.BUDGET_EXCEEDED:
                    # 冻结失败：本 UoW 回滚，预约行不会留下
                    # 契约 `03` §5：「E3002 | 409 点数 | 可用点数不足本次冻结报价」。
                    #
                    # 这里**必须**用 `PointsInsufficientError`（E3002），不能用
                    # `InsufficientBudgetError`（E0005）：后者是「AI 供应商现金费用
                    # 的 run 级上限」，前者是「客户点数不足」。混用会让前端把
                    # 「去充值点数」错提示成「稍后重试」——两个完全不同的用户动作。
                    raise PointsInsufficientError(
                        message=(
                            f"可用点数不足本次冻结：需要 {amount}，"
                            f"可用 {snap['available_points']}；"
                            "请充值或调整任务规模"
                        ),
                        reason=ReasonCode.BUDGET_EXCEEDED,
                    ) from exc
                raise
            await db.commit()
            log.info(
                "点数已冻结",
                extra=log_extra(
                    event_name="account.points.reserved",
                    operation_id=rid,
                ),
            )
            fresh = await reservations.get(
                db, tenant_id=tenant_id, reservation_id=rid
            )
            if fresh is None:  # pragma: no cover - 提交后必可读
                raise NotFoundError(message="点数预约不存在")
            return _view(fresh, reused=False)

    # ---------------- 结算 ----------------

    async def settle_points(
        self,
        *,
        tenant_id: str,
        reservation_id: str,
        actual_points: int,
    ) -> None:
        """按实际消耗结算。重复结算/已释放 → 幂等返回。"""
        actual = _non_negative(actual_points, field="actual_points")

        async def _attempt() -> None:
            await self._settle_once(
                tenant_id=tenant_id,
                reservation_id=reservation_id,
                actual=actual,
            )

        await _retry_on_revision_conflict(_attempt)

    async def _settle_once(
        self, *, tenant_id: str, reservation_id: str, actual: int
    ) -> None:
        accounts = PointsAccountRepository()
        reservations = PointsReservationRepository()

        async with session_scope(self._engine) as db:
            row = await reservations.get(
                db, tenant_id=tenant_id, reservation_id=reservation_id
            )
            if row is None:
                raise NotFoundError(message="点数预约不存在")
            if str(row["status"]) != "reserved":
                # 已结算/已释放：不重复扣，也不用报错（重试比报错安全）
                await db.commit()
                return
            snap = await accounts.snapshot(
                db, tenant_id=tenant_id, points_account_id=str(row["points_account_id"])
            )
            if snap is None:
                raise NotFoundError(message="积分账户不存在")
            await accounts.settle_points(
                db,
                tenant_id=tenant_id,
                points_account_id=str(row["points_account_id"]),
                reserved=int(row["reserved_points"]),
                actual=actual,
                expected_revision=int(snap["revision"]),
            )
            await reservations.mark_settled(
                db,
                tenant_id=tenant_id,
                reservation_id=reservation_id,
                expected_revision=int(row["revision"]),
                settled_points=actual,
            )
            await db.commit()
            log.info(
                "点数已结算",
                extra=log_extra(
                    event_name="account.points.settled",
                    operation_id=reservation_id,
                ),
            )

    # ---------------- 释放 ----------------

    async def release_points(
        self,
        *,
        tenant_id: str,
        reservation_id: str,
        reason: str,
    ) -> None:
        """释放冻结。已结算/已释放 → 幂等返回（不把点数退两次）。"""

        async def _attempt() -> None:
            await self._release_once(
                tenant_id=tenant_id,
                reservation_id=reservation_id,
                reason=reason,
            )

        await _retry_on_revision_conflict(_attempt)

    async def _release_once(
        self, *, tenant_id: str, reservation_id: str, reason: str
    ) -> None:
        accounts = PointsAccountRepository()
        reservations = PointsReservationRepository()

        async with session_scope(self._engine) as db:
            row = await reservations.get(
                db, tenant_id=tenant_id, reservation_id=reservation_id
            )
            if row is None:
                raise NotFoundError(message="点数预约不存在")
            if str(row["status"]) != "reserved":
                await db.commit()
                return
            snap = await accounts.snapshot(
                db, tenant_id=tenant_id, points_account_id=str(row["points_account_id"])
            )
            if snap is None:
                raise NotFoundError(message="积分账户不存在")
            await accounts.release_points(
                db,
                tenant_id=tenant_id,
                points_account_id=str(row["points_account_id"]),
                points=int(row["reserved_points"]),
                expected_revision=int(snap["revision"]),
            )
            await reservations.mark_released(
                db,
                tenant_id=tenant_id,
                reservation_id=reservation_id,
                expected_revision=int(row["revision"]),
            )
            await db.commit()
            log.info(
                "点数已释放",
                extra=log_extra(
                    event_name="account.points.released",
                    operation_id=reservation_id,
                ),
            )


# ---------------------------------------------------------------------------
# 小工具
# ---------------------------------------------------------------------------


def _positive_points(value: Any, *, field: str) -> int:
    """点数必须是正整数（0 点冻结在仓储层会被拒，这里先给出可读错误）。"""
    try:
        n = int(value)
    except (TypeError, ValueError):
        raise ValidationError(
            message=f"{field} 必须是整数", reason=ReasonCode.VALIDATION_FAILED
        ) from None
    if isinstance(value, bool) or n <= 0:
        raise ValidationError(
            message=f"{field} 必须 > 0", reason=ReasonCode.VALIDATION_FAILED
        )
    return n


def _non_negative(value: Any, *, field: str) -> int:
    try:
        n = int(value)
    except (TypeError, ValueError):
        raise ValidationError(
            message=f"{field} 必须是整数", reason=ReasonCode.VALIDATION_FAILED
        ) from None
    if isinstance(value, bool) or n < 0:
        raise ValidationError(
            message=f"{field} 不能为负", reason=ReasonCode.VALIDATION_FAILED
        )
    return n


def _view(row: dict, *, reused: bool) -> PointsReservationView:
    return PointsReservationView(
        reservation_id=str(row["reservation_id"]),
        points_account_id=str(row["points_account_id"]),
        status=str(row["status"]),
        reserved_points=int(row["reserved_points"]),
        revision=int(row["revision"]),
        reused=reused,
    )


async def _retry_on_revision_conflict(call):
    """revision 冲突时**重开事务**重试（同一事务里重读 revision 无意义）。"""
    last: Exception | None = None
    for _ in range(_MAX_ATTEMPTS):
        try:
            return await call()
        except ConflictError as exc:
            if exc.data.reason != ReasonCode.REVISION_CONFLICT:
                raise
            last = exc
        except SQLAlchemyError:  # pragma: no cover - 驱动层错误原样抛出
            raise
    assert last is not None  # pragma: no cover - 循环内必有异常
    raise last
