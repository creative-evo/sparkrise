"""account → 其它模块的点数 typed port（冻结 / 结算 / 释放）。

依据 `03` §4「内部命令与可靠事件」：

> | account | ``reserve_points`` / ``settle_points`` / ``release_points`` /
> ``refund_points`` / ``get_command_result`` | 点数账户/预约/不可变账单/Outbox；退款引用原单 |

`03` §4 只规定了**命令名与归属**，**没有给精确签名**（参数名、返回值、
错误码都未定）。本文件的签名是依下面三条硬约束推导的，具体形态待契约
owner（`31` 的 DTO 章节）确认：

1. `AGENTS.md`：「模块 Repository/ORM/Session/事务**私有**，跨模块只本地
   typed port / 安全 DTO / 本地 Outbox-Inbox」。所以 port **不接受
   ``AsyncSession``**——传 Session 就等于让调用方参与本模块事务，
   那是共享 Session，被架构测试禁止。每次调用由 adapter 自己开 UoW。
2. `25` §20.1：多个 owner 不是一个事务。所以调用方拿到的是「已提交的
   冻结」，而不是「参与我这次提交的冻结」；失败路径由调用方补偿 +
   冻结自身的 TTL 回收兜底（`runtime/scan_ports.py` 的
   ``_expire_points_reservations``）。
3. `03` §5：点数不足是 **409**（`E0005`，``data.reason=BUDGET_EXCEEDED``），
   仓库里既有 ``InsufficientBudgetError`` 就是这个语义。线上没有
   ``E3002`` 这个 wire 码（`common/contracts/errors.py` 只有
   `E0001`~`E0011`），所以这里**不发明** ``E3002``。

## 为什么 DTO 只有这几个字段

它们要跨模块，且可能进管理端可见的 ``result_summary``：
只带「预约标识 + 状态 + 点数 + 版本」，不带账户余额明细、不带定价、
不带 Session/ORM 对象。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol, runtime_checkable


@dataclass(frozen=True)
class PointsReservationView:
    """一次点数额度冻结的结果（安全 DTO）。

    ``reused=True`` 表示「同一个 (tenant, owner_service, owner_run_id)
    或同一 ``command_id`` 已经冻结过」——**没有重复扣**，
    调用方拿到的仍是那一条预约。
    """

    reservation_id: str
    points_account_id: str
    status: str
    reserved_points: int
    revision: int
    reused: bool = False


@runtime_checkable
class PointsPort(Protocol):
    """点数账户的跨模块端口（写：冻结 / 结算 / 释放）。

    ## 为什么三个方法都只收 ``tenant_id`` 与业务标识

    调用方（production / distribution / …）**不该**知道 tenant 级还是
    workspace 级的点位账户：那是 account 的领域决策。所以 ``reserve_points``
    允许不给 ``points_account_id``，由 account 按租户口径解析；
    给了就必须属于该租户（跨租户 ID 一律拒绝）。
    """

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
        """冻结 ``reserved_points`` 点。

        - **余额不足** → ``InsufficientBudgetError``（409 / ``BUDGET_EXCEEDED``）
        - 同一 ``source_ref`` 重复调用 → 返回原预约（``reused=True``），不重复冻结
        """
        ...

    async def settle_points(
        self,
        *,
        tenant_id: str,
        reservation_id: str,
        actual_points: int,
    ) -> None:
        """按实际消耗结算：``reserved`` 减少、``total`` 扣减 ``actual_points``。"""
        ...

    async def release_points(
        self,
        *,
        tenant_id: str,
        reservation_id: str,
        reason: str,
    ) -> None:
        """释放冻结（任务失败/取消），不扣点数。**非 reserved 状态视为已完成**。"""
        ...
