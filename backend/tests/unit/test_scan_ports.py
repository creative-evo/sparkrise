"""control 扫描端口契约测试。

真库 31 项验证已在 WL-153 完成（`/tmp/e2e_ctl.py`）。
"""

from __future__ import annotations

import ast
import inspect
import textwrap

import pytest

from sparkrise.runtime.control import ModuleName, TaskKind
from sparkrise.runtime.scan_ports import (
    MODULES_WITH_WORKFLOW,
    ModuleScanPort,
    build_ports,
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


class TestCoverage:
    """**七类扫描必须全部有实现**——缺一类就等于有一类工作永远没人做。"""

    def test_all_seven_kinds_have_handler(self) -> None:
        missing = [
            k.value for k in TaskKind
            if not hasattr(ModuleScanPort, f"_scan_{k.value}")
        ]
        assert missing == [], f"缺实现：{missing}"

    def test_seven_kinds(self) -> None:
        assert len(TaskKind) == 7

    def test_all_nine_modules_registered(self) -> None:
        ports = build_ports(engine=None)
        assert len(ports) == 9
        assert set(ports) == set(ModuleName)

    def test_unknown_kind_returns_zero(self) -> None:
        """未知类型返回 0 而不是抛错——新增 TaskKind 时不至于让整轮崩掉。"""
        src = _code_of(ModuleScanPort.scan)
        assert "return 0" in src


class TestWorkflowCapability:
    """**``account`` / ``ai`` 没有 workflow 表**——不能靠模块名推断。"""

    def test_account_and_ai_excluded(self) -> None:
        assert ModuleName.ACCOUNT not in MODULES_WITH_WORKFLOW
        assert ModuleName.AI not in MODULES_WITH_WORKFLOW

    def test_seven_modules_have_workflow(self) -> None:
        assert len(MODULES_WITH_WORKFLOW) == 7

    def test_due_checks_capability(self) -> None:
        """扫描 workflow 表前必须判断模块有没有这张表。

        否则 ``account`` / ``ai`` 会报 1146（表不存在）。
        """
        src = _code_of(ModuleScanPort._scan_due)
        assert "self.module not in MODULES_WITH_WORKFLOW" in src

    def test_config_cleanup_checks_capability(self) -> None:
        src = _code_of(ModuleScanPort._scan_config_cleanup)
        assert "self.module in MODULES_WITH_WORKFLOW" in src


class TestOutboxRecovery:
    def test_only_sending_with_expired_lease(self) -> None:
        """只回收「发送中且租约过期」的。

        回收 ``pending`` 的事件会抢走 worker 刚领的任务。
        """
        src = _code_of(ModuleScanPort._scan_outbox)
        assert "status = 'sending'" in src
        assert "lease_until < :now" in src

    def test_clears_lease_fields(self) -> None:
        src = _code_of(ModuleScanPort._scan_outbox)
        assert "delivery_lease_token = NULL" in src
        assert "lease_until = NULL" in src

    def test_resets_to_pending(self) -> None:
        src = _code_of(ModuleScanPort._scan_outbox)
        assert "SET status = 'pending'" in src

    def test_no_delivery(self) -> None:
        """**control 不做投递**——那是 worker 的职责（`24` §16 职责切分）。"""
        src = _code_of(ModuleScanPort._scan_outbox)
        assert "redis" not in src.lower()
        assert "httpx" not in src
        assert "http" not in src.lower()


class TestTimeoutCall:
    def test_clears_active_slot(self) -> None:
        """**超时调用必须同时清槽位**。

        不清的话该父步骤永远无法重试——而且不抛异常。
        """
        src = _code_of(ModuleScanPort._scan_unknown_call)
        assert "active_parent_slot = NULL" in src

    def test_only_ai_module(self) -> None:
        """只对 ai 有意义，其它模块直接返回 0。"""
        src = _code_of(ModuleScanPort._scan_unknown_call)
        assert "self.module is not ModuleName.AI" in src

    def test_grace_period(self) -> None:
        """到 deadline 不等于立刻超时——给宽限缓冲。

        供应商可能还在返回途中，立刻标超时会把成功调用误判成失败。
        """
        src = _code_of(ModuleScanPort._scan_unknown_call)
        assert "timedelta(minutes=" in src

    def test_only_in_flight(self) -> None:
        src = _code_of(ModuleScanPort._scan_unknown_call)
        assert "status IN ('pending', 'running')" in src


class TestFreezeExpiry:
    """冻结过期：**先还额度、再标 expired**。"""

    def test_budget_order(self) -> None:
        """顺序不能换。

        先标 expired 再还额度的话，若还额度那步失败，
        冻结行已不在 ``reserved`` 状态，下次扫描捞不到它，
        **额度永久泄漏**。
        """
        src = _code_of(ModuleScanPort._expire_budget_reservations)
        assert src.index("UPDATE ai_budget_account") < src.index(
            "UPDATE ai_budget_reservation"
        )

    def test_points_order(self) -> None:
        src = _code_of(ModuleScanPort._expire_points_reservations)
        assert src.index("UPDATE account_points_account") < src.index(
            "UPDATE account_points_reservation"
        )

    def test_budget_greatest(self) -> None:
        """``GREATEST(..., 0)`` ——重复执行安全（不会扣成负数）。"""
        src = _code_of(ModuleScanPort._expire_budget_reservations)
        assert "GREATEST(reserved_amount - :amt, 0)" in src

    def test_points_greatest(self) -> None:
        src = _code_of(ModuleScanPort._expire_points_reservations)
        assert "GREATEST(reserved_points - :pts, 0)" in src

    def test_expire_has_status_condition(self) -> None:
        """标 expired 带 ``status = 'reserved'``——保证只标一次。"""
        src = _code_of(ModuleScanPort._expire_budget_reservations)
        assert "AND status = 'reserved'" in src

    def test_only_reserved_expires(self) -> None:
        """只处理 ``reserved``，已结算/已释放的不动。"""
        src = _code_of(ModuleScanPort._expire_budget_reservations)
        assert "WHERE status = 'reserved'" in src


class TestBillingOrder:
    def test_only_awaiting_payment(self) -> None:
        """**只 expired 未支付订单**。

        已支付的被过期覆盖，会让「钱收了但订单失效」。
        渠道晚到的回调应走「异常入账 + 人工处理」。
        """
        src = _code_of(ModuleScanPort._scan_billing_order)
        assert "status = 'awaiting_payment'" in src

    def test_only_account_module(self) -> None:
        src = _code_of(ModuleScanPort._scan_billing_order)
        assert "self.module is not ModuleName.ACCOUNT" in src


class TestTombstone:
    def test_no_physical_delete(self) -> None:
        """**只推进到 ``purging``，不物理删**。

        物理删除涉及消息、轮次、附件，应由专门的清理 job 在确认
        无引用后执行。
        """
        src = _code_of(ModuleScanPort._scan_tombstone)
        assert "DELETE" not in src
        assert "SET status = 'purging'" in src

    def test_requires_purge_after_passed(self) -> None:
        src = _code_of(ModuleScanPort._scan_tombstone)
        assert "purge_after <= :now" in src
        assert "purged_at IS NULL" in src

    def test_only_conversation_module(self) -> None:
        src = _code_of(ModuleScanPort._scan_tombstone)
        assert "self.module is not ModuleName.CONVERSATION" in src


class TestRetention:
    def test_no_physical_delete(self) -> None:
        """保留期处理**不物理删除**——物理删除是独立的数据治理流程。"""
        src = _code_of(ModuleScanPort._scan_retention)
        assert "DELETE" not in src

    def test_alert_suppressed(self) -> None:
        src = _code_of(ModuleScanPort._scan_retention)
        assert "delivery_status = 'suppressed'" in src

    def test_dead_letter_discarded(self) -> None:
        src = _code_of(ModuleScanPort._scan_retention)
        assert "status = 'discarded'" in src

    def test_only_resolved_alerts(self) -> None:
        """只处理已解决的告警——未解决的不能因为「旧」就不推。"""
        src = _code_of(ModuleScanPort._scan_retention)
        assert "status = 'resolved'" in src

    def test_day_thresholds(self) -> None:
        src = _code_of(ModuleScanPort._scan_retention)
        assert "days=30" in src
        assert "days=90" in src


class TestBounded:
    """所有扫描都必须**有界**。"""

    @pytest.mark.parametrize(
        "kind",
        [k.value for k in TaskKind],
    )
    def test_uses_limit(self, kind: str) -> None:
        fn = getattr(ModuleScanPort, f"_scan_{kind}")
        src = _code_of(fn)
        # 要么有 LIMIT，要么是「只需要返回 0」的早退
        has_limit = "LIMIT" in src
        early_return = "return 0" in src and "UPDATE" not in src
        assert has_limit or early_return, f"{kind} 无界"


class TestDependencyDirection:
    def test_runtime_does_not_import_modules(self) -> None:
        """``runtime`` 不该 import 任何业务模块的表名。

        反过来由 ``scan_ports`` 做装配，保持依赖方向干净。
        """
        import sparkrise.runtime.control as ctl

        src = inspect.getsource(ctl)
        assert "from sparkrise.modules" not in src

    def test_port_uses_protocol(self) -> None:
        import sparkrise.runtime.control as ctl

        src = inspect.getsource(ctl)
        assert "class ScanPort(Protocol)" in src
