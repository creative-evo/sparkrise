"""充值入账确认（`UE-pay-06`）。

## 这一段到底是什么

`UE-pay-06` 记的是：`RechargeOrderRepository.mark_paid` **全仓零生产调用**，
而它是全仓唯一把订单写成 ``status='paid'`` 的地方。后果是整条资金链路从起点
就不存在：

```
客户付款 → 无回调入口（grep "callbacks/v1" 零命中）
        → 无人调 mark_paid
        → 订单永远停在 awaiting_payment
        → AC-21 退款要求 status='paid'（billing.py:691）
        → 退款入口永不满足前置条件
```

本模块补的是「线下收到款之后，把『已收款』这件事登记进系统」这一段：
写一条 ``kind='receipt'`` 的现金资金分录，并用 CAS 把订单推进到 ``paid``。
它与 ``refunds.confirm_refund_disbursed`` 完全同构（那一半是出款，这一半是入款）。

## 为什么不开 HTTP 端点

与退款确认同理：真实收款发生在系统外（对公转账 / 线下核款），触发者是财务，
而管理端的 ``payment.confirm_receipt`` 依赖 ``MG-12`` 的 owner 执行适配器——
当前恒 503（``admin_operations.py:981-984`` 自述「未注册任何 owner 执行适配器」）。
在这里直接开 HTTP 口就等于绕过一层尚未实现的授权。

先只给服务层方法；等 ``MG-12`` 适配器立项时，由它以 ``admin_operation_id``
为凭据调用这里。

## 事务边界

**不 commit、不开事务**，完全使用调用方给的 ``session``：
调用方负责 ``session_scope`` + ``commit``。任何异常都必须让整个事务回滚，
否则会出现「分录写了、订单没推进」的半成品。

## 幂等

| 层 | 防什么 | 在哪里 |
| --- | --- | --- |
| `uk (merchant_ref, external_transaction_id)` | 同一笔银行流水重复登记 | ``CashEntryRepository.record`` 先查后插 + DDL 唯一键 |
| `uk (tenant_id, command_id)` | 我方命令重试 | 同上 |
| `uk (tenant_id, order_id, settlement_slot)` | 同一订单第二条收款分录 | DDL；``settlement_slot='receipt'`` |
| 状态检查 + CAS | 订单已不是 ``awaiting_payment`` | 本文件 + ``mark_paid`` |
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sparkrise.common.contracts.errors import (
    ConflictError,
    NotFoundError,
    ReasonCode,
    ValidationError,
)
from sparkrise.modules.account.infrastructure.persistence.billing_repositories import (
    CashEntryRepository,
    RechargeOrderRepository,
)

#: 收款分录的结算槽位。与 ``refunds.REFUND_SETTLEMENT_SLOT`` 成对：
#: 一单最多一条 receipt + 一条 refund（DDL 唯一键按 ``(tenant, order, slot)``）。
RECEIPT_SETTLEMENT_SLOT = "receipt"


async def confirm_receipt_paid(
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
    """登记「客户已付款」并推进订单到 ``paid``。

    参数全部是**银行侧事实**或**双人核验主体**——没有一个是「状态开关」：

    - ``merchant_ref`` / ``external_transaction_id`` / ``occurred_at``：
      真实到账流水（``account_cash_entry`` 的 NOT NULL 字段）；
    - ``evidence_ref`` / ``evidence_payload``：财务受权档案与凭证指纹；
    - ``admin_operation_id``：产生这条分录的**已批准管理操作**
      （DDL 外键指向 ``account_admin_operation``，不是自造串）；
    - ``actor_operator_id`` / ``approver_operator_id``：双人核验，且不得相同。

    返回：``{"order_id", "status", "receipt_entry_id", "cash_entry", "idempotent"}``。

    ## 已知未闭合：点数不会增加（`UE-pay-02` / `UE-pay-06`）

    本函数只处理资金。充值应同时增加点数余额（``points_account``），
    但**点数发放（入账）写入路径当前不存在**（``total_points`` 只有扣减）；
    客户点数的冻结/结算在 account 自己的 ``PointsPort``（由 asset/production
    调用），不在 ``ai`` 编排器（ai 操作的是 ``ai_budget_reservation``，
    是平台现金成本预算）。
    """

    orders = RechargeOrderRepository()
    cash = CashEntryRepository()

    row = await orders.get(session, tenant_id=tenant_id, order_id=order_id)
    if row is None:
        raise NotFoundError(message="订单不存在")

    order_status = str(row["status"])

    # ---- 幂等出口：已经登记过收款（重复调用 / 网络重试） ----------------
    #
    # 这里**绝不能**再走一次 record()：若调用方这次换了银行流水号，
    # record() 会插入第二条 receipt 分录，而订单已经是 paid——
    # 那才是真正的重复记账。所以先看订单上的 receipt_entry_id。
    if order_status == "paid":
        receipt_entry_id = row.get("receipt_entry_id")
        if not receipt_entry_id:
            raise ConflictError(
                message="订单已是 paid 但缺少 receipt_entry_id，数据异常需人工核对"
            )
        entries = await cash.list_for_order(
            session, tenant_id=tenant_id, order_id=order_id
        )
        recorded = next(
            (e for e in entries if str(e["entry_id"]) == str(receipt_entry_id)), None
        )
        if recorded is None:
            raise ConflictError(message="订单已支付，但对应资金分录查不到，需人工核对")
        same_txn = (
            str(recorded.get("merchant_ref")) == merchant_ref
            and str(recorded.get("external_transaction_id")) == external_transaction_id
        )
        if not same_txn:
            raise ConflictError(
                message="该订单已由另一笔到账登记为已支付，请核对银行流水"
            )
        return {
            "order_id": order_id,
            "status": "paid",
            "receipt_entry_id": str(receipt_entry_id),
            "cash_entry": recorded,
            "idempotent": True,
        }

    if order_status != "awaiting_payment":
        # 已 expired / cancelled 的订单不允许再支付——渠道晚到的回调
        # 应走「异常入账 + 人工处理」，不能直接激活订单。
        raise ConflictError(
            message=f"订单当前状态为 {order_status}，只有待支付订单可登记收款"
        )

    amount = row.get("cash_amount")
    if amount is None:
        raise ValidationError(
            message="订单缺少现金金额，无法登记收款分录",
            reason=ReasonCode.VALIDATION_FAILED,
        )

    request_payload = {
        "order_id": order_id,
        "kind": "receipt",
        "amount": str(amount),
        "merchant_ref": merchant_ref,
        "external_transaction_id": external_transaction_id,
        "evidence_ref": evidence_ref,
        "actor_operator_id": actor_operator_id,
        "approver_operator_id": approver_operator_id,
        "admin_operation_id": admin_operation_id,
    }

    from sqlalchemy.exc import IntegrityError

    try:
        entry = await cash.record(
            session,
            tenant_id=tenant_id,
            order_id=order_id,
            kind="receipt",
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
            origin_entry_id=None,
            settlement_slot=RECEIPT_SETTLEMENT_SLOT,
            occurred_at=occurred_at,
        )
    except IntegrityError as exc:
        # 通常是 settlement 唯一键（同单第二条 receipt）或流水唯一键被撞
        raise ConflictError(
            message="该订单已有收款资金分录（结算槽位/流水唯一约束），疑似重复登记"
        ) from exc

    entry_id = str(entry["entry_id"])

    try:
        await orders.mark_paid(
            session,
            tenant_id=tenant_id,
            order_id=order_id,
            receipt_entry_id=entry_id,
            expected_revision=int(row["revision"]),
        )
    except ConflictError:
        # CAS 失败有两种可能：别人先做完了（幂等），或状态真的不对。
        latest = await orders.get(session, tenant_id=tenant_id, order_id=order_id)
        if (
            latest is not None
            and str(latest["status"]) == "paid"
            and str(latest.get("receipt_entry_id")) == entry_id
        ):
            return {
                "order_id": order_id,
                "status": "paid",
                "receipt_entry_id": entry_id,
                "cash_entry": entry,
                "idempotent": True,
            }
        raise

    # `UE-notif-01`：入账成功后通知买家（幂等键按订单固定）
    from sparkrise.modules.account.infrastructure.persistence.billing_repositories import (  # noqa: PLC0415
        NotificationRepository,
    )

    await NotificationRepository().push(
        session,
        tenant_id=tenant_id,
        account_id=str(row["buyer_account_id"]),
        ntype="billing",
        title="充值已到账",
        target_url=f"/billing/orders/{order_id}",
        source_service="account",
        source_event_id=f"receipt_paid:{order_id}",
        body=f"订单 {order_id} 的充值已登记到账，点数发放将在服务开通后执行。",
    )

    return {
        "order_id": order_id,
        "status": "paid",
        "receipt_entry_id": entry_id,
        "cash_entry": entry,
        "idempotent": False,
    }
