"""退款出款确认（`UE-pay-01` ③ 系统内段）。

## 这一段到底是什么

`UE-pay-01` 当初被记成「退款出款链路整体缺失」。核查后分成两半，**只有这一半
能在本项目内闭合**：

| 段 | 谁做 | 现状 |
| --- | --- | --- |
| ① 客户申请退款（AC-21） | 客户 | 已完成：`paid → refunding`，202，`refund_entry_id` 保持 NULL |
| ② 管理端授权（`payment.authorize_refund`） | 管理端审批流 | **只有参数校验，没有执行适配器**（MG-12 恒 503） |
| ③ 真实汇款 | 财务线下银行转账 | **系统外**，人工完成（`UE-35` 已选「线下对公双人核款」），不是缺陷 |
| ③′ 系统内登记（本文件） | 本服务 | 此前**一行没写**：`refunded` 与 `refund_entry_id` 全仓无写入 |

本模块实现 ③′：**线下已汇款之后，把「已出款」这件事登记进系统**——
写一条 `kind='refund'` 的现金资金分录，并用 CAS 把订单推进到 `refunded`。

## 为什么不开 HTTP 端点

出款确认的触发者是**财务线下操作之后的系统登记**，它与管理端
`payment.authorize_refund` 的审批流是两回事。当前 `MG-12` 自己写着
「未注册任何 owner 执行适配器，返回 503 并保持 approved」
（`admin_operations.py:981-984`）。如果这里直接开一个 HTTP 口，就等于**绕过
一层尚未实现的授权**：任何拿到财务岗位的人都能跳过审批把订单标成已退款。

所以先只给服务层方法；等 `MG-12` 的 owner 适配器立项时，由它以
`admin_operation_id` 为凭据调用这里。

## 事务边界

本函数**不 commit、不开事务**，完全使用调用方给的 `session`：
- 调用方负责 `session_scope` + `commit`；
- 任何异常（含 CAS 冲突）都必须让整个事务回滚，否则会出现「分录写了、
  订单没推进」的半成品状态。

## 幂等

四层，从下往上：

| 层 | 防什么 | 在哪里 |
| --- | --- | --- |
| `uk (merchant_ref, external_transaction_id)` | 同一笔银行流水重复登记 | `CashEntryRepository.record` 先查后插 + DDL 唯一键 |
| `uk (tenant_id, command_id)` | 我方命令重试 | 同上 |
| `uk (tenant_id, order_id, settlement_slot)` | **同一订单第二次退款分录**（重复记账） | DDL；`settlement_slot='refund'` |
| 状态检查 + CAS | 订单已不是 `refunding` | 本文件 + `mark_refund_disbursed` |

`settlement_slot` 在 DDL 注释里就是「限制订单仅一次入点及全额退款」，
所以即使调用方换一个银行流水号再登记一次，数据库也会挡住第二条 refund 分录。
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy.exc import IntegrityError

from sparkrise.common.contracts.errors import (
    ConflictError,
    NotFoundError,
    ReasonCode,
    ValidationError,
)
from sparkrise.common.observability.logging import get_logger, log_extra
from sparkrise.modules.account.infrastructure.persistence.billing_repositories import (
    CashEntryRepository,
    RechargeOrderRepository,
)

log = get_logger("account.refunds")

#: 退款分录的结算槽位（DDL：`kind` 为 receipt/refund 时取 kind，限制一单一次退款）。
REFUND_SETTLEMENT_SLOT = "refund"


async def confirm_refund_disbursed(
    session: Any,
    *,
    tenant_id: str,
    order_id: str,
    admin_operation_id: str,
    actor_operator_id: str,
    approver_operator_id: str,
    merchant_ref: str,
    external_transaction_id: str,
    evidence_ref: str,
    evidence_payload: dict,
    command_id: str,
    occurred_at: datetime | None = None,
) -> dict:
    """登记「线下已汇款完成」并推进订单到 ``refunded``。

    参数全部是**银行侧事实**或**双人核验主体**——没有一个是「状态开关」：

    - ``merchant_ref`` / ``external_transaction_id`` / ``occurred_at``：
      真实汇款流水（`account_cash_entry` 的 NOT NULL 字段）；
    - ``evidence_ref`` / ``evidence_payload``：财务受权档案与凭证指纹；
    - ``admin_operation_id``：产生这条分录的**已批准管理操作**
      （DDL 外键指向 `account_admin_operation`，不是自造串）；
    - ``actor_operator_id`` / ``approver_operator_id``：双人核验，且不得相同
      （`CashEntryRepository.record` 会拒）。

    返回：``{"order_id", "status", "refund_entry_id", "cash_entry", "idempotent"}``。

    ## 已知未闭合：退款后不回收点数（`UE-pay-02`）

    本函数**只处理资金**（写 refund 分录 + 推进订单状态），**不动点数**。
    退款成功后，客户已入账的点数仍然留在账上——资金已退、点数仍在，
    双向流失。返回 dict 用 ``points_reclaimed=False`` 显式标出（不是「待重试」）。

    **为什么不在这里补**（注释归因订正，2026-12）：客户点数的冻结/结算/释放
    在 **account 自己的** ``PointsPort``/``account_points_reservation``（由
    asset/production 调用），**不在** ai 编排器（ai 操作的是
    ``ai_budget_reservation``，那是平台现金成本预算，不是客户点数）。
    且当前没有点数发放/入账的写入路径（``total_points`` 只有扣减），
    「已入账点数」尚不存在；订单→点数账本的映射也不存在
    （``refund_reservation_id`` 是空列，全仓零写入）。

    **不要在此处写半个实现**：半吊子的点数回收（比如不区分「已消耗」与
    「未使用」一律全额退回）会让人以为账平了，比不做更危险。
    """
    # TODO(UE-pay-02): 退款成功后应回收已入账点数（refund_reservation_id 指向的预留）。
    # 前置条件：点数发放（入账）链路 + 订单→点数账本映射（当前均未实现）。
    # 不要在此处写半个实现——半吊子的点数回收会让人以为账平了。
    orders = RechargeOrderRepository()
    cash = CashEntryRepository()

    row = await orders.get(session, tenant_id=tenant_id, order_id=order_id)
    if row is None:
        raise NotFoundError(message="订单不存在")

    order_status = str(row["status"])

    # ---- 幂等出口 1：已经登记过退款（重复调用 / 网络重试） --------------
    #
    # 这里**绝不能**再走一次 record()：若调用方这次换了银行流水号，
    # record() 会插入第二条 refund 分录，而订单已经是 refunded——
    # 那才是真正的重复记账。所以先看订单上的 refund_entry_id。
    if order_status == "refunded":
        refund_entry_id = row.get("refund_entry_id")
        if not refund_entry_id:
            # 数据自相矛盾：状态已退款但没指向任何分录。不猜、不修，报冲突。
            raise ConflictError(message="订单已是 refunded 但缺少 refund_entry_id，数据异常需人工核对")
        entries = await cash.list_for_order(session, tenant_id=tenant_id, order_id=order_id)
        recorded = next((e for e in entries if str(e["entry_id"]) == str(refund_entry_id)), None)
        if recorded is None:
            raise ConflictError(message="订单已退款，但对应资金分录查不到，需人工核对")
        # 同一次出款（同一银行流水）→ 幂等成功；不同流水 → 说明订单已被另一笔退款占住
        same_txn = (
            str(recorded.get("merchant_ref")) == merchant_ref
            and str(recorded.get("external_transaction_id")) == external_transaction_id
        )
        if not same_txn:
            raise ConflictError(message="该订单已由另一笔出款登记为已退款，请核对银行流水")
        return {
            "order_id": order_id,
            "status": "refunded",
            "refund_entry_id": str(refund_entry_id),
            "cash_entry": recorded,
            "idempotent": True,
            "points_reclaimed": False,
            "points_not_reclaimed_reason": "UE-pay-02",
        }

    if order_status != "refunding":
        raise ConflictError(
            message=f"只有退款申请中的订单可确认出款（当前 {order_status}）"
        )

    amount = row.get("cash_amount")
    if amount is None:
        raise ValidationError(
            message="订单缺少现金金额，无法登记退款分录",
            reason=ReasonCode.VALIDATION_FAILED,
        )

    # 退款分录指回**原收款分录**：优先 refund_source_entry_id（差异收款场景），
    # 否则用收款的 receipt_entry_id。两者都为空时仍允许登记（DDL 允许 NULL），
    # 但会失去「同一原收款只退一次」的唯一键保护——所以如实写清。
    origin_entry_id = row.get("refund_source_entry_id") or row.get("receipt_entry_id")

    request_payload = {
        "order_id": order_id,
        "kind": "refund",
        "amount": str(amount),
        "merchant_ref": merchant_ref,
        "external_transaction_id": external_transaction_id,
        "evidence_ref": evidence_ref,
        "actor_operator_id": actor_operator_id,
        "approver_operator_id": approver_operator_id,
        "admin_operation_id": admin_operation_id,
    }

    try:
        entry = await cash.record(
            session,
            tenant_id=tenant_id,
            order_id=order_id,
            kind="refund",
            amount=amount,
            currency=str(row.get("currency") or "CNY"),
            merchant_ref=merchant_ref,
            external_transaction_id=external_transaction_id,
            evidence_ref=evidence_ref,
            evidence_payload=evidence_payload,
            admin_operation_id=admin_operation_id,
            actor_operator_id=actor_operator_id,
            approver_operator_id=approver_operator_id,
            command_id=command_id,
            request_payload=request_payload,
            origin_entry_id=origin_entry_id,
            settlement_slot=REFUND_SETTLEMENT_SLOT,
            occurred_at=occurred_at,
        )
    except IntegrityError as exc:
        # 走到这里通常是 settlement 唯一键（同单第二条 refund）或
        # origin 唯一键（同一原收款退第二次）被撞——都是「重复记账」，不静默。
        raise ConflictError(
            message="该订单已有退款资金分录（结算槽位/原分录唯一约束），疑似重复登记"
        ) from exc

    entry_id = str(entry["entry_id"])

    # 若命中的是「同一银行流水已登记」，确认那条分录确实属于本订单，
    # 否则会把别人的分录写成本订单的退款（FK 会通过，但会计上是错的）。
    if entry.get("duplicate"):
        entries = await cash.list_for_order(session, tenant_id=tenant_id, order_id=order_id)
        if not any(str(e["entry_id"]) == entry_id for e in entries):
            raise ConflictError(
                message="同一银行流水号已登记到其他订单，拒绝复用该资金分录"
            )

    try:
        await orders.mark_refund_disbursed(
            session,
            tenant_id=tenant_id,
            order_id=order_id,
            expected_revision=int(row["revision"]),
            refund_entry_id=entry_id,
        )
    except ConflictError:
        # CAS 失败有两种可能：别人先做完了（幂等），或状态真的不对。
        #
        # `UE-pay-03`：下面这个「latest.refund_entry_id == entry_id」判据的**安全性
        # 依赖一个隐含前提**——`entry_id` 是本次新生成的、密码学随机的 UUID 式串
        # （`_new_id()` → `f"cash_{secrets.token_hex(12)}"`），别人不可能抢先把
        # 这个值写进订单。所以「订单上挂着这个 id」只可能是本次 `record()` 命中的
        # 既有分录（`duplicate=True`，没真插入）。
        #
        # ⚠️ 如果以后有人把 `entry_id` 改成**可预测或可复用**的值（比如用订单号拼接、
        # 或改成自增序列），这个论证立刻失效：并发下两个请求可能生成同一个 id，
        # 于是「id 相等」不再等于「同一笔分录」，幂等判据会把别人的分录当成本次的，
        # 静默返回成功并指向错误分录——**资损且无报错**。
        #
        # 对应测试：`tests/unit/test_account_refund_disbursed.py::TestIdempotency`
        # 与 `tests/unit/test_billing_id_randomness.py`（断言 id 形状与熵源）。
        latest = await orders.get(session, tenant_id=tenant_id, order_id=order_id)
        if (
            latest is not None
            and str(latest["status"]) == "refunded"
            and str(latest.get("refund_entry_id")) == entry_id
        ):
            return {
                "order_id": order_id,
                "status": "refunded",
                "refund_entry_id": entry_id,
                "cash_entry": entry,
                "idempotent": True,
                "points_reclaimed": False,
                "points_not_reclaimed_reason": "UE-pay-02",
            }
        raise

    # `UE-notif-01`：通知必须真的产生，不能只留一个零调用的 push 原语。
    # 放在 CAS 之后——只有订单真的推进到 refunded 才通知，幂等分支（上面 early
    # return）不重复推。`source_event_id` 用订单号，重复调用由
    # uk(tenant, account, source_service, source_event_id) 吞掉。
    from sparkrise.modules.account.infrastructure.persistence.billing_repositories import (  # noqa: PLC0415
        NotificationRepository,
    )

    await NotificationRepository().push(
        session,
        tenant_id=tenant_id,
        account_id=str(row["buyer_account_id"]),
        ntype="billing",
        title="退款已完成",
        target_url=f"/billing/orders/{order_id}",
        source_service="account",
        source_event_id=f"refund_disbursed:{order_id}",
        body=f"订单 {order_id} 的退款已登记完成，金额以银行流水为准。",
    )

    log.info(
        "退款已登记但未回收点数（UE-pay-02）",
        extra=log_extra(
            event_name="account.refund.points_not_reclaimed",
            operation_id=order_id,
            safe_reason="UE-pay-02",
        ),
    )
    return {
        "order_id": order_id,
        "status": "refunded",
        "refund_entry_id": entry_id,
        "cash_entry": entry,
        "idempotent": False,
        "points_reclaimed": False,
        "points_not_reclaimed_reason": "UE-pay-02",
    }
