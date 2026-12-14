"""account 剩余 11 张表契约测试。

真库 68 项验证已在 WL-151 完成（`/tmp/e2e_account.py`）。
"""

from __future__ import annotations

import ast
import inspect
import re
import textwrap

import pytest

from sparkrise.common.contracts.errors import ValidationError
from sparkrise.modules.account.infrastructure.persistence.billing_repositories import (
    ADMIN_OP_STATUS,
    BILLING_OPERATIONS,
    CASH_KINDS,
    NOTIFICATION_TYPES,
    ORDER_STATUS,
    POINTS_RESERVATION_STATUS,
    POINTS_SCOPE_KINDS,
    POLICY_STATUS,
    REFUND_KINDS,
    WORKSPACE_STATUS,
    AdminOperationRepository,
    BillingRecordRepository,
    BusinessPolicyRepository,
    CashEntryRepository,
    MembershipScopeRepository,
    NotificationRepository,
    PlatformOperatorRepository,
    PointsAccountRepository,
    PointsReservationRepository,
    RechargeOrderRepository,
    WorkspaceRepository,
)


def _code_of(fn) -> str:
    tree = ast.parse(textwrap.dedent(inspect.getsource(fn)))
    node = tree.body[0]
    body = node.body
    if body and isinstance(body[0], ast.Expr) and isinstance(
        getattr(body[0], "value", None), ast.Constant
    ) and isinstance(body[0].value.value, str):
        body = body[1:]
    return "\n".join(ast.unparse(n) for n in body)


def _has(src: str, pattern: str) -> bool:
    return re.search(pattern, src) is not None


# ---------------------------------------------------------------------------
# 积分账户：两层账
# ---------------------------------------------------------------------------


class TestPointsTwoTier:
    """积分**只有 total / reserved 两层，没有 spent**。"""

    def test_no_spent_column(self) -> None:
        """与 ai 的现金账（limit/spent/reserved 三层）不同。

        积分不是真金白银，余额由流水推导即可；现金必须有「限额」
        这个外部约定概念，所以要多一层。
        """
        src = _code_of(PointsAccountRepository.settle_points)
        assert "spent" not in src
        assert "total_points = total_points - :act" in src

    def test_available_is_total_minus_reserved(self) -> None:
        src = _code_of(PointsAccountRepository.snapshot)
        assert _has(src, r"available_points.:\s*total - reserved")

    def test_reserve_uses_conditional_update(self) -> None:
        """``reserved + new <= total`` 由 DB 保证原子性。

        先查再改在并发下会同时通过检查，一起冻就超额。
        """
        src = _code_of(PointsAccountRepository.reserve_points)
        assert "reserved_points + :pts <= total_points" in src
        assert "revision = :rev" in src

    def test_reserve_rejects_zero(self) -> None:
        src = _code_of(PointsAccountRepository.reserve_points)
        assert "冻结积分必须 > 0" in src

    def test_settle_greatest_prevents_negative(self) -> None:
        """``GREATEST(reserved - res, 0)`` 防负数。

        重复结算时 reserved 会变负，之后 available 就虚高。
        """
        src = _code_of(PointsAccountRepository.settle_points)
        assert "GREATEST(reserved_points - :res, 0)" in src

    def test_scope_key_is_bare_id_not_prefixed(self) -> None:
        """**积分账的 ``scope_key`` 是裸 id，不带 ``tenant:`` 前缀**。

        这与 ai 的目录表（`tenant:<id>`）不同，是两套表各自的既有口径。
        混用会让两边的数据永远关联不上。
        """
        src = _code_of(PointsAccountRepository.get_or_create)
        assert 'skey = scope_key or tenant_id' in src
        assert "tenant:" not in src

    def test_tenant_scope_excludes_workspace(self) -> None:
        """``scope_kind=tenant`` 时 ``workspace_id`` 必须为空（`26` §524）。"""
        src = _code_of(PointsAccountRepository.get_or_create)
        assert "scope_kind=tenant 时 workspace_id 必须为空" in src

    def test_workspace_requires_id(self) -> None:
        src = _code_of(PointsAccountRepository.get_or_create)
        assert "scope_kind=workspace 时 workspace_id 必填" in src

    def test_scope_kinds(self) -> None:
        assert POINTS_SCOPE_KINDS == {"tenant", "workspace"}


# ---------------------------------------------------------------------------
# 点数冻结
# ---------------------------------------------------------------------------


class TestPointsReservation:
    def test_one_reservation_per_run(self) -> None:
        """**``uk (tenant, owner_service, owner_run_id)``——同一 run 只能冻一次**。

        生成任务重试时若再冻一次，同一个任务就扣两份积分。
        """
        src = _code_of(PointsReservationRepository.create)
        assert "owner_service = :os" in src
        assert "owner_run_id = :orid" in src

    def test_reuse_returns_existing(self) -> None:
        src = _code_of(PointsReservationRepository.create)
        assert _has(src, r"reused.:\s*True")

    def test_command_id_dedup(self) -> None:
        """``uk (tenant, command_id)``——我方命令重复也复用。"""
        src = _code_of(PointsReservationRepository.create)
        assert "command_id = :c" in src
        assert "dup_cmd" in src

    def test_no_insert_ignore(self) -> None:
        """**不能用 ``INSERT IGNORE``**——它会静默吞掉 FK 失败等真实错误。

        本轮真库验证时踩过：`INSERT IGNORE` 导致 membership 静默没建成，
        后面报 1452 却看不出根因。
        """
        src = _code_of(PointsReservationRepository.create)
        assert "IGNORE" not in src.upper().replace("INSERT_IGNORE_CHECK", "")

    def test_settle_only_from_reserved(self) -> None:
        src = _code_of(PointsReservationRepository.mark_settled)
        assert "status = 'reserved'" in src

    def test_status_enum(self) -> None:
        assert POINTS_RESERVATION_STATUS == {
            "reserved", "settled", "released", "expired",
        }


# ---------------------------------------------------------------------------
# 积分流水
# ---------------------------------------------------------------------------


class TestBillingRecord:
    def test_negative_change_allowed(self) -> None:
        """扣积分是负数——不能套 `_money()`（它拒负数）。"""
        src = _code_of(BillingRecordRepository.record)
        assert "_money(change_points" not in src

    def test_zero_change_rejected(self) -> None:
        """零变化流水没有审计价值，只会污染账本。"""
        src = _code_of(BillingRecordRepository.record)
        assert "change_points 不能为 0" in src

    def test_refund_requires_origin(self) -> None:
        src = _code_of(BillingRecordRepository.record)
        assert "退款必须指明 origin_bill_id" in src

    def test_refund_dedup_by_origin_and_kind(self) -> None:
        """**``uk (tenant, origin_bill_id, refund_kind)`` 是资损防线**。

        同一笔账单每种退款类型只能退一次，防「重复退款」。
        """
        src = _code_of(BillingRecordRepository.record)
        assert "origin_bill_id = :ob" in src
        assert "refund_kind = :rk" in src
        assert _has(src, r"refund_already_exists")

    def test_command_id_dedup_first(self) -> None:
        """命令幂等优先于退款幂等——本地重复不必查退款表。"""
        src = _code_of(BillingRecordRepository.record)
        assert src.index("command_id = :c") < src.index("origin_bill_id = :ob")

    def test_balance_chain_verification(self) -> None:
        """余额链必须可校验：**增量与余额快照双记录**。

        只有增量 → 查余额要全表累加；
        只有余额 → 无法解释「为什么变了」。
        """
        recs = [
            {"bill_id": "b1", "change_points": 100, "balance_after": 1100},
            {"bill_id": "b2", "change_points": -50, "balance_after": 1050},
        ]
        out = BillingRecordRepository.verify_chain(recs, opening_balance=1000)
        assert out["ok"] is True
        assert out["final_balance"] == 1050

    def test_chain_detects_break(self) -> None:
        recs = [
            {"bill_id": "b1", "change_points": 100, "balance_after": 1100},
            {"bill_id": "b2", "change_points": -50, "balance_after": 9999},
        ]
        out = BillingRecordRepository.verify_chain(recs, opening_balance=1000)
        assert out["ok"] is False
        assert len(out["broken"]) == 1

    def test_chain_continues_after_break(self) -> None:
        """断点后以库中值为新基准继续，一次报出全部断点。"""
        recs = [
            {"bill_id": "b1", "change_points": 100, "balance_after": 9999},
            {"bill_id": "b2", "change_points": 10, "balance_after": 10009},
        ]
        out = BillingRecordRepository.verify_chain(recs, opening_balance=1000)
        assert out["ok"] is False
        assert len(out["broken"]) == 1

    def test_operations_enum(self) -> None:
        assert BILLING_OPERATIONS == {
            "grant", "deduct", "refund", "adjust", "reserve", "settle",
        }

    def test_refund_kinds(self) -> None:
        assert REFUND_KINDS == {"full", "partial", "goodwill"}


# ---------------------------------------------------------------------------
# 现金分录：纯追加
# ---------------------------------------------------------------------------


class TestCashEntry:
    """``account_cash_entry`` **没有 revision / updated_at**（真库核实）。"""

    def test_no_revision_in_insert(self) -> None:
        """纯追加账本，不能套 CAS 基类（会写不存在的列 → 1054）。"""
        src = _code_of(CashEntryRepository.record)
        assert "revision" not in src

    def test_no_updated_at_in_insert(self) -> None:
        src = _code_of(CashEntryRepository.record)
        assert "updated_at" not in src

    def test_only_created_at(self) -> None:
        src = _code_of(CashEntryRepository.record)
        assert "created_at" in src

    def test_channel_transaction_dedup(self) -> None:
        """**``uk (merchant_ref, external_transaction_id)``——支付渠道回调去重**。

        渠道重试是最常见的重复入账来源。
        """
        src = _code_of(CashEntryRepository.record)
        assert "merchant_ref = :mr" in src
        assert "external_transaction_id = :ext" in src
        assert _has(src, r"channel_txn")

    def test_self_approval_blocked(self) -> None:
        src = _code_of(CashEntryRepository.record)
        assert "actor_operator_id == approver_operator_id" in src
        assert "AUTH_SELF_APPROVAL_DENIED" in src

    def test_evidence_hash_required(self) -> None:
        """``evidence_hash`` 保证「凭证就是当时那份」。"""
        src = _code_of(CashEntryRepository.record)
        assert "evidence_hash" in src

    def test_all_operator_fields_required(self) -> None:
        src = _code_of(CashEntryRepository.record)
        for f in ("actor_operator_id", "approver_operator_id", "admin_operation_id"):
            assert f in src

    def test_kinds_enum(self) -> None:
        assert CASH_KINDS == {"receipt", "refund", "chargeback", "adjustment"}


# ---------------------------------------------------------------------------
# 充值订单
# ---------------------------------------------------------------------------


class TestRechargeOrder:
    def test_offer_snapshot_required(self) -> None:
        """价格政策会变，订单必须记录下单那一刻的「多少钱换多少积分」。"""
        src = _code_of(RechargeOrderRepository.create)
        assert "offer_snapshot 不能为空" in src

    def test_creation_command_idempotent(self) -> None:
        src = _code_of(RechargeOrderRepository.create)
        assert "creation_command_id = :c" in src

    def test_paid_only_from_awaiting(self) -> None:
        """已 expired / cancelled 的订单不允许再支付。

        渠道晚到的回调应走「异常入账 + 人工处理」，不能直接激活订单。
        """
        src = _code_of(RechargeOrderRepository.mark_paid)
        assert "status = 'awaiting_payment'" in src

    def test_order_status_enum(self) -> None:
        assert "awaiting_payment" in ORDER_STATUS
        assert "paid" in ORDER_STATUS


# ---------------------------------------------------------------------------
# 通知 / 工作空间 / 策略
# ---------------------------------------------------------------------------


class TestNotification:
    def test_source_event_dedup(self) -> None:
        """**``uk (tenant, account_id, source_service, source_event_id)``**。

        事件系统是至少一次投递，消费方重投很常见；
        没有这个键会刷出重复通知。
        """
        src = _code_of(NotificationRepository.push)
        assert "source_service = :ss" in src
        assert "source_event_id = :se" in src

    def test_target_url_required(self) -> None:
        """通知必须可跳转，否则用户点了没反应。"""
        src = _code_of(NotificationRepository.push)
        assert "target_url 不能为空" in src

    def test_types_enum(self) -> None:
        assert NOTIFICATION_TYPES == {
            "system", "task", "billing", "security", "review",
        }


class TestWorkspace:
    def test_legacy_project_globally_unique(self) -> None:
        """``uk (legacy_project_id)`` **不含 tenant**——全局唯一。

        保证「一个旧项目只映射到一个新空间」。
        """
        src = inspect.getsource(WorkspaceRepository)
        assert "legacy_project_id" in src
        assert "全局唯一" in src

    def test_name_required(self) -> None:
        src = _code_of(WorkspaceRepository.create)
        assert "name 不能为空" in src

    def test_status_enum(self) -> None:
        assert WORKSPACE_STATUS == {"active", "archived"}


class TestBusinessPolicy:
    def test_active_key_only_when_active(self) -> None:
        """``uk (scope_key, active_key)`` 保证同时只有一个 active。

        ``active_key`` 只在 ``status='active'`` 时等于 ``policy_key``，
        否则 NULL（NULL 不参与唯一判定）——草稿和历史可以有任意多条。
        """
        src = inspect.getsource(BusinessPolicyRepository)
        assert "active_key" in src
        assert "NULL" in src

    def test_activate_retires_old_first(self) -> None:
        """先退旧再激活新，否则撞 ``uk (scope_key, active_key)``。"""
        src = _code_of(BusinessPolicyRepository.activate)
        assert src.index("status = 'retired'") < src.index("active_key")

    def test_no_tenant_id_column(self) -> None:
        """**这张表没有 ``tenant_id``**，用 ``scope_key`` 表达归属（真库核实）。"""
        src = _code_of(BusinessPolicyRepository.publish)
        assert "scope_key = tenant_id if tenant_id else" in src
        assert "tenant_id = :t" not in src

    def test_tenant_falls_back_to_platform(self) -> None:
        src = _code_of(BusinessPolicyRepository.get_active)
        assert _has(src, r"platform")

    def test_status_enum(self) -> None:
        assert POLICY_STATUS == {"draft", "active", "retired"}


# ---------------------------------------------------------------------------
# 运维操作
# ---------------------------------------------------------------------------


class TestAdminOperation:
    def test_no_tenant_id_column(self) -> None:
        """**这张表也没有 ``tenant_id``**（真库核实），用 ``target_tenant_id``。"""
        src = _code_of(AdminOperationRepository.request)
        assert "target_tenant_id" in src
        assert "tenant_id = :t" not in src

    def test_auth_context_required(self) -> None:
        """运维操作必须能追溯「当时用的什么凭据、什么会话」。"""
        src = _code_of(AdminOperationRepository.request)
        assert "authentication_context 不能为空" in src

    def test_self_approval_blocked(self) -> None:
        src = _code_of(AdminOperationRepository.approve)
        assert "requester_operator_id <> :approver" in src
        assert "AUTH_SELF_APPROVAL_DENIED" in src

    def test_approval_requires_unexpired(self) -> None:
        src = _code_of(AdminOperationRepository.approve)
        assert "expires_at > :__now" in src

    def test_execute_only_after_approved(self) -> None:
        """**未审批不能执行**——这是双人复核的实际生效点。"""
        src = _code_of(AdminOperationRepository.mark_executed)
        assert "status = 'approved'" in src

    def test_double_idempotency(self) -> None:
        """``uk (requester, idempotency_key)`` 与 ``uk (command_id)`` 双保险。"""
        src = _code_of(AdminOperationRepository.request)
        assert "idempotency_key = :ik" in src
        assert "command_id" in src

    def test_status_enum(self) -> None:
        assert "pending_approval" in ADMIN_OP_STATUS
        assert "executed" in ADMIN_OP_STATUS


# ---------------------------------------------------------------------------
# 资源授权
# ---------------------------------------------------------------------------


class TestMembershipScope:
    def test_grant_is_update_not_insert(self) -> None:
        """同一成员对同一资源只有一条授权，改权限是 UPDATE。"""
        src = _code_of(MembershipScopeRepository.grant)
        assert "existing" in src
        assert "cas_update(" in src

    def test_descendants_default_false(self) -> None:
        """默认不下延到子节点——显式授权比隐式继承安全。"""
        sig = inspect.signature(MembershipScopeRepository.grant)
        assert sig.parameters["include_descendants"].default is False

    def test_expired_means_denied(self) -> None:
        """过期授权**拒绝但不删行**，保留审计痕迹。"""
        src = _code_of(MembershipScopeRepository.check)
        assert _has(src, r"expired")
        assert "DELETE" not in src

    def test_three_denial_reasons(self) -> None:
        src = _code_of(MembershipScopeRepository.check)
        assert _has(src, r"no_grant")
        assert _has(src, r"expired")
        assert _has(src, r"action_not_granted")

    def test_empty_actions_rejected(self) -> None:
        src = _code_of(MembershipScopeRepository.grant)
        assert "actions 不能为空" in src


class TestPlatformOperator:
    def test_oidc_identity_is_natural_key(self) -> None:
        """``uk (oidc_issuer, oidc_subject)`` 是身份的唯一真身。"""
        src = _code_of(PlatformOperatorRepository.upsert_from_oidc)
        assert "oidc_issuer = :iss" in src
        assert "oidc_subject = :sub" in src

    def test_permission_version_only_on_role_change(self) -> None:
        """**只有角色变了才递增权限版本**。

        每次登录都递增会让所有缓存失效，等于把缓存机制废掉。
        """
        src = _code_of(PlatformOperatorRepository.upsert_from_oidc)
        assert "if roles_changed:" in src
        assert "permission_version = permission_version + 1" in src

    def test_permission_version_not_in_caspec(self) -> None:
        """``CasSpec`` 的 assignments 是「列 = 绑定值」，不能写表达式。

        本轮真库验证前修正过：曾试图传 `"permission_version + 1"` 字符串，
        会被当成值绑定，导致把字符串写进 bigint 列。
        """
        src = inspect.getsource(PlatformOperatorRepository.upsert_from_oidc)
        # assignments 字典里不许出现 permission_version
        start = src.index("assignments={")
        end = src.index("},", start)
        assert "permission_version" not in src[start:end]

    def test_issuer_required(self) -> None:
        src = _code_of(PlatformOperatorRepository.upsert_from_oidc)
        assert "oidc_issuer / oidc_subject 不能为空" in src
