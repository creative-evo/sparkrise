"""ai 编排器契约测试。

真库 45 项验证已在 WL-148 完成（`/tmp/e2e_orc.py`）。

这里断言的是**运行时不会报错、只会静默出错**的顺序类不变量。
编排器的全部风险都在「顺序」上：步骤换位后照样跑通，但会漏钱、
卡死槽位、或两边数据永久不一致。
"""

from __future__ import annotations

import inspect
from decimal import Decimal

import pytest

from sparkrise.modules.ai.application.orchestrator import (
    DEFAULT_RESERVE_HEADROOM,
    DESTINATION_CALL_FINISHED,
    TERMINAL_STATUSES,
    AiCallOrchestrator,
    CallHandle,
    CallPlan,
    FinishResult,
)


class TestModuleInvariants:
    """模块级常量与设计约定的硬约束。"""

    def test_terminal_statuses(self) -> None:
        assert TERMINAL_STATUSES == {
            "succeeded", "failed", "timeout", "cancelled",
        }

    def test_terminal_excludes_running(self) -> None:
        """``pending`` / ``running`` 不是终态——混进来会让完成校验形同虚设。"""
        assert "pending" not in TERMINAL_STATUSES
        assert "running" not in TERMINAL_STATUSES

    def test_outbox_destination(self) -> None:
        assert DESTINATION_CALL_FINISHED == "ai.call.finished"

    def test_reserve_headroom_is_positive_and_above_one(self) -> None:
        """冻结余量必须 > 1。

        等于 1 时，实际费用只要超预估一分钱就会「结算额 > 冻结额」，
        账户的 ``GREATEST(reserved - res, 0)`` 会把差额留在 spent 上，
        reserved 却减到 0——账面看起来对，实际这笔多花的钱是从
        别人的冻结里偷的。
        """
        assert DEFAULT_RESERVE_HEADROOM > Decimal("1")


class TestBeginCallOrdering:
    """`begin_call` 的步骤顺序——换位就会漏钱或卡死。"""

    def test_quote_before_reserve(self) -> None:
        """必须先报价再冻结。

        反了的话：冻结额度时还不知道要冻多少（只能拍一个数），
        或者先冻一个估值再按真实价改，中间的差额窗口没有保护。
        """
        src = inspect.getsource(AiCallOrchestrator.begin_call)
        assert src.index("await self.quote(") < src.index(
            "await self._budget.reserve_amount("
        )

    def test_slot_check_before_reserve(self) -> None:
        """**槽位检查必须在冻结额度之前**。

        槽位冲突是高频正常路径（重试、上游并发）。若放在冻结之后，
        每次冲突都要先占额度再回滚——账面无损失，但白白多跑一次
        带行锁的条件更新，在预算账户这种热点行上会明显放大竞争。
        """
        src = inspect.getsource(AiCallOrchestrator.begin_call)
        assert src.index("await self._assert_slot_free(") < src.index(
            "await self._budget.reserve_amount("
        )

    def test_quote_after_idempotency_check(self) -> None:
        """幂等检查必须最先。

        反了的话：同一逻辑调用的重试会先算一遍价、再发现是复用——
        虽然不冻结，但报价里可能抛 PolicyNotConfiguredError，
        让一个本来应该成功的幂等重试失败。
        """
        src = inspect.getsource(AiCallOrchestrator.begin_call)
        assert src.index("await self._find_by_logical_key(") < src.index(
            "await self.quote("
        )

    def test_reserve_before_insert_call(self) -> None:
        """先占额度、再落调用行。

        反了的话：调用行已存在但额度没占住。若此时进程崩溃，
        库里有一条 pending 调用占着槽位，而账上一分钱没冻——
        别的调用会以为还有额度。
        """
        src = inspect.getsource(AiCallOrchestrator.begin_call)
        assert src.index("await self._budget.reserve_amount(") < src.index(
            "await self._call.create("
        )

    def test_call_inserted_before_reservation(self) -> None:
        """**先插调用行、后插冻结行**（FK 方向决定）。

        `ai_budget_reservation` 有 FK 指向 `ai_provider_call`，
        而 `ai_provider_call.budget_reservation_id` 没有 FK。
        反过来插会 1452。
        """
        src = inspect.getsource(AiCallOrchestrator.begin_call)
        assert src.index("await self._call.create(") < src.index(
            "await self._reservation.create("
        )

    def test_ids_pre_generated(self) -> None:
        """两个 id 都要**预生成**，不能用仓储返回的。

        因为调用行要先把 ``budget_reservation_id`` 填上（NOT NULL），
        而冻结行那时还不存在——只能填一个提前生成好的 id。
        """
        src = inspect.getsource(AiCallOrchestrator.begin_call)
        assert "self._call.new_call_id()" in src
        assert "self._reservation.new_reservation_id()" in src
        assert src.index("new_call_id()") < src.index("await self._call.create(")
        assert src.index("new_reservation_id()") < src.index("await self._call.create(")


class TestQuoteSafety:
    """报价环节——算错钱比不可用更严重。"""

    def test_missing_pricing_rejected(self) -> None:
        """定价取不到必须拒绝，**不能默认按 0 计费**。

        按 0 计费 → 调用全部免费跑、预算账户一分不扣，
        发现时已经烧掉大量成本。
        """
        src = inspect.getsource(AiCallOrchestrator.quote)
        assert "PolicyNotConfiguredError" in src
        assert "in_price is None and out_price is None" in src

    def test_inactive_model_rejected(self) -> None:
        """非 active 状态（retired/disabled/draft）不可调用。"""
        src = inspect.getsource(AiCallOrchestrator.quote)
        assert 'mv.get("status") != "active"' in src

    def test_inactive_provider_account_rejected(self) -> None:
        src = inspect.getsource(AiCallOrchestrator.quote)
        assert 'acct.get("status") != "active"' in src

    def test_negative_tokens_rejected(self) -> None:
        src = inspect.getsource(AiCallOrchestrator.quote)
        assert "预估 token 数不能为负" in src

    def test_reserve_never_zero(self) -> None:
        """冻结额必须 >= 0.000001。

        0 会被 ``reserve_amount`` 拒绝，导致一个合法的小额调用失败。
        """
        src = inspect.getsource(AiCallOrchestrator.quote)
        assert 'reserve = Decimal("0.000001")' in src

    def test_price_is_decimal_not_float(self) -> None:
        """金额全程 Decimal。

        用 float 累加会漂移，对账时差额永远查不出来。
        源码里不允许出现 float(...) 参与金额计算。
        """
        src = inspect.getsource(AiCallOrchestrator.quote)
        assert "Decimal(str(in_price" in src
        assert "float(" not in src


class TestFinishCallOrdering:
    """`finish_call` 的四步顺序。"""

    def test_complete_comes_first(self) -> None:
        """**``complete`` 必须最先**——它负责清槽位。

        若放在最后，中途任一步抛错回滚，槽位就一直占着，
        该父步骤永远无法重试（纯静默故障）。
        """
        src = inspect.getsource(AiCallOrchestrator.finish_call)
        assert src.index("await self._call.complete(") < src.index(
            "await self._cost.record("
        )

    def test_settle_after_record(self) -> None:
        """先记分录、再结算账户。

        反了的话：账户已经扣了钱，但分录写失败 → 无法解释这笔钱
        花在哪，对账时是死账。
        """
        src = inspect.getsource(AiCallOrchestrator.finish_call)
        assert src.index("await self._cost.record(") < src.index(
            "after = await self._budget.settle("
        )

    def test_outbox_last_and_same_transaction(self) -> None:
        """Outbox 必须**最后**追加，且**不新开事务**。

        文档要求「与结算同事务」。源码里若出现 ``session.begin()``
        或新的 ``session_scope``，就说明另起了事务，业务与消息不再原子。
        """
        src = inspect.getsource(AiCallOrchestrator.finish_call)
        assert src.index("await self._budget.settle(") < src.index(
            "await self._outbox.append("
        )
        # 不允许在方法内新开事务/新会话
        assert "session.begin()" not in src
        assert "session_scope(" not in src

    def test_only_success_broadcasts(self) -> None:
        """**只有 succeeded 才广播**。

        失败/超时也广播的话，下游会反复拉起注定失败的处理，
        形成死信风暴。
        """
        src = inspect.getsource(AiCallOrchestrator.finish_call)
        assert 'if status == "succeeded":' in src

    def test_zero_cost_skips_entry_but_still_settles(self) -> None:
        """0 元不记分录，但**仍然要 settle** 把冻结释放掉。

        跳过 settle 的话，冻结额度永久挂在那里，可用额度持续缩水。
        """
        src = inspect.getsource(AiCallOrchestrator.finish_call)
        assert "if actual > 0:" in src
        # settle 不在那个 if 里面
        assert src.index("if actual > 0:") < src.index(
            "after = await self._budget.settle("
        )

    def test_non_terminal_rejected(self) -> None:
        src = inspect.getsource(AiCallOrchestrator.finish_call)
        assert "status not in TERMINAL_STATUSES" in src

    def test_negative_actual_cost_rejected(self) -> None:
        src = inspect.getsource(AiCallOrchestrator.finish_call)
        assert "actual_cost 不能为负" in src

    def test_reservation_settled_or_released(self) -> None:
        """有费用 → settled，无费用 → released。**不能一律 settled**。

        0 元却标 settled，会对账时产生「已结算但金额为 0」的噪音记录。
        """
        src = inspect.getsource(AiCallOrchestrator.finish_call)
        assert "mark_settled(" in src
        assert "mark_released(" in src

    def test_default_charge_key_derived(self) -> None:
        """未给 ``provider_charge_key`` 时用 ``call_id + command_id`` 派生。

        派生值必须**稳定**：同一调用同一条命令重投要得到同一 key，
        才能被 ``uk(provider_account_ref, provider_charge_key)`` 拦住。
        """
        src = inspect.getsource(AiCallOrchestrator.finish_call)
        assert "hashlib.sha256(" in src
        assert "handle.call_id" in src
        assert "cmd" in src

    def test_revision_refetched_before_settle(self) -> None:
        """结算前必须**重新取**账户 revision。

        ``begin_call`` 时的 revision 在并发调用下早已过期，
        直接拿来 CAS 会假冲突。
        """
        src = inspect.getsource(AiCallOrchestrator.finish_call)
        assert "_budget_current_revision(" in src
        assert src.index("snap = await self._budget.snapshot(") < src.index(
            "after = await self._budget.settle("
        )


class TestAbortCall:
    """中止语义：不扣钱、但必须清槽位与释放冻结。"""

    def test_clears_slot(self) -> None:
        src = inspect.getsource(AiCallOrchestrator.abort_call)
        assert "await self._call.complete(" in src
        assert '"cancelled"' in src

    def test_releases_freeze(self) -> None:
        src = inspect.getsource(AiCallOrchestrator.abort_call)
        assert "await self._budget.release(" in src

    def test_marks_reservation_released(self) -> None:
        src = inspect.getsource(AiCallOrchestrator.abort_call)
        assert "mark_released(" in src

    def test_no_cost_entry(self) -> None:
        """中止**不记分录**：这次外呼没有发生或结果作废，不产生费用。"""
        src = inspect.getsource(AiCallOrchestrator.abort_call)
        assert "_cost.record(" not in src

    def test_no_outbox(self) -> None:
        """中止不广播，避免下游误以为有结果可取。"""
        src = inspect.getsource(AiCallOrchestrator.abort_call)
        assert "_outbox.append(" not in src


class TestReuseSafety:
    """幂等复用的边界。"""

    def test_terminal_call_not_reusable(self) -> None:
        """**已终结的调用不能被「复用」**。

        复用等于假装它还在跑：调用方拿到 call_id 去查结果，
        发现是上一次的旧结果，误当成本次产出。
        """
        src = inspect.getsource(AiCallOrchestrator._find_by_logical_key)
        assert "if row[\"status\"] in TERMINAL_STATUSES:" in src
        assert "已终结" in src

    def test_reuse_does_not_reserve(self) -> None:
        """复用路径必须在 ``reserve_amount`` **之前** return。

        否则每次重试都多冻一份钱，重试 5 次就冻了 5 倍。
        """
        src = inspect.getsource(AiCallOrchestrator.begin_call)
        reuse_ret = src.index("return existing")
        assert reuse_ret < src.index("await self._budget.reserve_amount(")

    def test_reuse_restores_handle(self) -> None:
        """复用要还原完整句柄（含 budget_account_id / reserved_amount）。

        缺字段的话，后续 ``finish_call`` 无法结算——冻结永远挂着。
        """
        src = inspect.getsource(AiCallOrchestrator._find_by_logical_key)
        for f in (
            "budget_account_id", "reserved_amount", "provider_account_ref",
            "model_version_id", "currency",
        ):
            assert f in src, f"缺 {f}"

    def test_reuse_join_reservation(self) -> None:
        """冻结行用 LEFT JOIN。

        用 INNER JOIN 的话，冻结行还没建时（极窄窗口）就查不到调用，
        会被误判成「不存在」从而重复创建。
        """
        src = inspect.getsource(AiCallOrchestrator._find_by_logical_key)
        assert "LEFT JOIN ai_budget_reservation" in src


class TestSlotPrecheck:
    def test_reason_code(self) -> None:
        src = inspect.getsource(AiCallOrchestrator._assert_slot_free)
        assert "ReasonCode.CALL_SLOT_OCCUPIED" in src

    def test_slot_composed_from_run_and_step(self) -> None:
        src = inspect.getsource(AiCallOrchestrator._assert_slot_free)
        assert 'slot = f"{parent_run_id}:{parent_step_key}"' in src

    def test_raises_conflict(self) -> None:
        src = inspect.getsource(AiCallOrchestrator._assert_slot_free)
        assert "ConflictError" in src


class TestDataclasses:
    def test_call_plan_fields(self) -> None:
        plan = CallPlan(
            model_version_id="m1",
            provider_code="openai",
            provider_account_ref="p1",
            currency="CNY",
            pricing={"input_per_1k": "0.000002"},
            estimated_cost=Decimal("0.000005"),
            reserve_amount=Decimal("0.000006"),
        )
        assert plan.currency == "CNY"

    def test_call_handle_defaults(self) -> None:
        h = CallHandle(
            call_id="c1",
            budget_reservation_id="r1",
            budget_account_id="b1",
            tenant_id="t1",
            caller_service="production",
            parent_run_id="run1",
            parent_step_key="step1",
            logical_call_key="l1",
            provider_code="openai",
            provider_account_ref="p1",
            model_version_id="m1",
            currency="CNY",
            estimated_cost=Decimal("0"),
            reserved_amount=Decimal("0"),
            deadline_at=None,  # type: ignore[arg-type]
            revision=1,
        )
        assert h.reused is False
        assert h.extra == {}

    def test_finish_result_fields(self) -> None:
        r = FinishResult(
            call_id="c1",
            status="succeeded",
            actual_cost=Decimal("0.000005"),
            settled=True,
            cost_entry_id="e1",
            cost_duplicate=False,
            budget_account_id="b1",
            spent_amount=Decimal("0.000005"),
            available_amount=Decimal("49.999995"),
            outbox_event_id="ev1",
            outbox_appended=True,
        )
        assert r.settled is True


class TestOrchestratorDependencyInjection:
    def test_all_repos_injectable(self) -> None:
        """所有仓储都可注入——测试里要能替换成假实现。"""
        sig = inspect.signature(AiCallOrchestrator.__init__)
        for name in (
            "budget", "reservation", "call", "cost",
            "provider_account", "model_version", "outbox",
        ):
            assert name in sig.parameters, f"缺 {name}"

    def test_orchestrator_is_stateless(self) -> None:
        """编排器只持有仓储引用，**不持有 session**。

        持有 session 会让它绑定到某个连接，无法在 worker 的
        多任务复用与测试的多事务隔离之间切换。
        """
        sig = inspect.signature(AiCallOrchestrator.__init__)
        assert "session" not in sig.parameters
