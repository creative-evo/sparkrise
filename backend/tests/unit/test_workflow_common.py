"""workflow 五件套通用仓储契约测试。

真库 57 项验证已在 WL-150 完成（`/tmp/e2e_wf.py`）。

这里断言的是**并发与顺序类不变量**：租约、陈旧 worker、seq 连续性、
审批绑定。这些错了不会抛异常，只会让多个 worker 同时跑、
或者让旧结果覆盖新结果。
"""

from __future__ import annotations

import ast
import inspect
import textwrap

import pytest

from sparkrise.common.contracts.errors import ConflictError, ValidationError
from sparkrise.common.workflow import (
    APPROVAL_STATUS,
    ATTEMPT_STATUS,
    MODULES,
    RUN_FINISH_SOURCES,
    RUN_STATUS,
    RUN_STATUS_INTERNAL,
    RUN_TERMINAL,
    RUN_TRANSITIONS,
    STEP_STATUS,
    WorkflowApprovalRepository,
    WorkflowAttemptRepository,
    WorkflowEventRepository,
    WorkflowRunRepository,
    WorkflowStepRepository,
    assert_run_finish,
    assert_run_transition,
)


def _code_of(fn) -> str:
    """取函数**去掉 docstring 后的真实代码**。

    **必须用 AST，不能用字符串匹配**：docstring 里往往正好提到
    被禁止的写法（如「不能用 MAX(seq)+1」），字符串匹配会误判。
    这个坑在 WL-149 已经踩过一次。
    """
    tree = ast.parse(textwrap.dedent(inspect.getsource(fn)))
    node = tree.body[0]
    body = node.body
    if body and isinstance(body[0], ast.Expr) and isinstance(
        getattr(body[0], "value", None), ast.Constant
    ) and isinstance(body[0].value.value, str):
        body = body[1:]
    return "\n".join(ast.unparse(n) for n in body)


class TestModuleWhitelist:
    """表名是拼接的——**必须白名单防注入**。"""

    def test_nine_modules(self) -> None:
        assert MODULES == {
            "account", "asset", "plan", "production", "distribution",
            "insight", "viral", "ai", "conversation",
        }

    def test_unknown_module_rejected(self) -> None:
        with pytest.raises(ValidationError, match="未知模块"):
            WorkflowRunRepository("hacker")

    def test_every_repo_checks_module(self) -> None:
        """**5 个仓储都要校验**，漏一个就有一条注入路径。"""
        for cls in (
            WorkflowRunRepository,
            WorkflowStepRepository,
            WorkflowAttemptRepository,
            WorkflowEventRepository,
            WorkflowApprovalRepository,
        ):
            with pytest.raises(ValidationError):
                cls("evil; DROP TABLE x")

    def test_table_names(self) -> None:
        assert WorkflowRunRepository("ai").table == "ai_workflow_run"
        assert WorkflowStepRepository("ai").table == "ai_workflow_step"
        assert WorkflowAttemptRepository("ai").table == "ai_workflow_attempt"
        assert WorkflowEventRepository("ai").table == "ai_workflow_event"
        assert WorkflowApprovalRepository("ai").table == "ai_workflow_approval"


class TestRunLease:
    """租约而非锁——进程崩溃后能自然过期。"""

    def test_acquire_requires_three_conditions(self) -> None:
        """三个条件缺一不可。

        | 缺哪个 | 后果 |
        | --- | --- |
        | ``status IN (queued, retrying)`` | 别人在跑时被抢，双份执行 |
        | ``next_attempt_at<=now`` | 退避期被无视，失败立即重试打爆上游 |
        | ``lease_until<now`` | 还活着的 worker 被抢，两个 worker 同时跑 |
        """
        src = inspect.getsource(WorkflowRunRepository.acquire_lease)
        assert "status IN ('queued', 'retrying')" in src
        assert "next_attempt_at <= :now" in src
        assert "(lease_until IS NULL OR lease_until < :now)" in src

    def test_epoch_incremented_on_acquire(self) -> None:
        """``lease_epoch + 1``——这是防陈旧 worker 的核心机制。"""
        src = inspect.getsource(WorkflowRunRepository.acquire_lease)
        assert "lease_epoch = lease_epoch + 1" in src

    def test_renew_checks_epoch_and_worker(self) -> None:
        """续租必须同时校验 epoch 与 worker_id。

        只校验 epoch：同一 epoch 被两个 worker 拿到时会互相续租。
        """
        src = inspect.getsource(WorkflowRunRepository.renew_lease)
        assert "lease_epoch = :ep" in src
        assert "leased_by = :wid" in src
        assert "status = 'running'" in src

    def test_finish_checks_epoch(self) -> None:
        """收尾必须带 epoch——**防陈旧 worker 覆盖新结果**。"""
        src = inspect.getsource(WorkflowRunRepository.finish)
        assert "lease_epoch = :ep" in src
        # 源状态是参数化的 running|finalizing，仍是条件更新的一部分
        assert "status = :fst" in src

    def test_finish_only_terminal(self) -> None:
        """只接受终态，且源状态必须成对（running/finalizing → 终态）。"""
        src = inspect.getsource(WorkflowRunRepository.finish)
        assert "assert_run_finish" in src

    def test_finish_rejects_non_terminal(self) -> None:
        with pytest.raises(ValidationError):
            assert_run_finish("running", "running")
        with pytest.raises(ConflictError):
            assert_run_finish("queued", "succeeded")

    def test_finish_clears_lease(self) -> None:
        """收尾必须清租约，否则下一次领取会被 ``lease_until`` 拦住。"""
        src = inspect.getsource(WorkflowRunRepository.finish)
        assert "lease_until = NULL" in src
        assert "lease_token = NULL" in src

    def test_reap_only_expired(self) -> None:
        """回收只动**租约已过期**的，不动仍活跃的。

        否则一个跑了 130 秒、lease 120 秒的长任务会被误回收，
        另一个 worker 接起来 → 双份执行。
        """
        src = inspect.getsource(WorkflowRunRepository.reap_expired_leases)
        assert "status = 'running' AND lease_until < :now" in src

    def test_reap_keeps_epoch(self) -> None:
        """回收**不重置 epoch**——重置会让旧 worker 的写又合法了。"""
        src = _code_of(WorkflowRunRepository.reap_expired_leases)
        set_clause = src.split("SET", 1)[1].split("WHERE")[0]
        assert "lease_epoch" not in set_clause


class TestRunRetry:
    def test_dead_vs_failed_distinguished(self) -> None:
        """``dead``（重试耗尽，需人介入）≠ ``failed``（业务失败，重试无用）。

        混为一谈会让运维无法区分「该修数据」和「该重放」。
        """
        src = inspect.getsource(WorkflowRunRepository.retry_or_dead)
        # 未耗尽落契约的 retrying（退避窗口），耗尽落内部 dead
        assert '"dead" if exhausted else "retrying"' in src
        assert "RUN_TERMINAL" in inspect.getsource(WorkflowRunRepository) or (
            "dead" in RUN_TERMINAL
        )

    def test_backoff_delays_next_attempt(self) -> None:
        src = inspect.getsource(WorkflowRunRepository.retry_or_dead)
        assert "now + timedelta(seconds=delay_seconds)" in src

    def test_retry_checks_epoch(self) -> None:
        src = inspect.getsource(WorkflowRunRepository.retry_or_dead)
        assert "lease_epoch = :ep" in src


class TestRunBudget:
    """run 级二次预算——防病态 run 吃掉整个月额度。"""

    def test_checks_steps_and_tokens(self) -> None:
        src = inspect.getsource(WorkflowRunRepository.consume_budget)
        assert "consumed_steps + :ds <= max_steps" in src
        assert "consumed_tokens + :dt <= max_tokens" in src

    def test_requires_lease_epoch(self) -> None:
        src = inspect.getsource(WorkflowRunRepository.consume_budget)
        assert "lease_epoch = :ep" in src

    def test_note_about_two_budgets(self) -> None:
        """文档必须说明与 ai 预算账户的区别。

        只查账户不查 run 上限，一个循环调用的 run 能吃光整月额度。
        """
        src = inspect.getsource(WorkflowRunRepository.consume_budget)
        assert "ai_budget_account" in src
        assert "病态 run" in src

    def test_start_requires_all_three_limits(self) -> None:
        """三个上限都必填，不给默认值——强制调用方想清楚。"""
        sig = inspect.signature(WorkflowRunRepository.start)
        for f in ("max_steps", "max_tokens", "max_cost"):
            assert sig.parameters[f].default is inspect.Parameter.empty, f


class TestStepUniqueness:
    def test_input_hash_in_unique_key(self) -> None:
        """``uk (tenant, run_id, step_key, step_version, input_hash)``。

        只按 ``(run_id, step_key)`` 唯一就无法表达
        「同一逻辑步骤的多次不同输入」——输入变了会被覆盖，
        历史输入与结果对不上，无法复现。
        """
        src = inspect.getsource(WorkflowStepRepository.upsert)
        assert "step_key = :sk" in src
        assert "step_version = :sv" in src
        assert "input_hash = :ih" in src

    def test_input_change_creates_new_row(self) -> None:
        """输入变化**必须新建行**而不是覆盖。

        源码里不应出现 ON DUPLICATE KEY UPDATE 之类会覆盖的写法。
        """
        src = _code_of(WorkflowStepRepository.upsert)
        assert "ON DUPLICATE KEY UPDATE" not in src

    def test_hash_computed_server_side(self) -> None:
        sig = inspect.signature(WorkflowStepRepository.upsert)
        assert "input_hash" not in sig.parameters

    def test_start_only_from_pending(self) -> None:
        src = inspect.getsource(WorkflowStepRepository.start)
        assert "status = 'pending'" in src

    def test_finish_records_epoch(self) -> None:
        """``completed_lease_epoch`` 记录是哪一次租约完成的，可追溯。"""
        src = inspect.getsource(WorkflowStepRepository.finish)
        assert "completed_lease_epoch" in src


class TestEventSequence:
    def test_seq_from_run_counter_not_max(self) -> None:
        """**必须用 run 上的计数器，不能用 ``MAX(seq)+1``**。

        ``MAX(seq)+1`` 在并发下会取到同一个值，撞
        ``uk (tenant, run_id, seq)``。
        """
        src = _code_of(WorkflowEventRepository.append)
        assert "last_event_seq = last_event_seq + 1" in src
        assert "MAX(seq)" not in src

    def test_advance_before_insert(self) -> None:
        """先推进计数器拿到 seq，再插事件。反了就拿不到 seq。"""
        src = inspect.getsource(WorkflowEventRepository.append)
        assert src.index("last_event_seq = last_event_seq + 1") < src.index(
            "INSERT INTO"
        )

    def test_contiguous_check_detects_gap(self) -> None:
        """空洞必须能被检出。

        消费方若跳过空洞继续，会基于不完整状态做决策。
        """
        events = [{"seq": 1}, {"seq": 2}, {"seq": 4}]
        out = WorkflowEventRepository.check_contiguous(events)
        assert out["ok"] is False
        assert out["missing"] == [3]

    def test_contiguous_check_ok(self) -> None:
        events = [{"seq": 1}, {"seq": 2}, {"seq": 3}]
        out = WorkflowEventRepository.check_contiguous(events)
        assert out["ok"] is True
        assert out["missing"] == []
        assert out["last_seq"] == 3

    def test_contiguous_check_empty(self) -> None:
        out = WorkflowEventRepository.check_contiguous([], from_seq=1)
        assert out["ok"] is True
        assert out["last_seq"] == 0

    def test_contiguous_check_from_offset(self) -> None:
        """从 seq=5 开始读时，空洞判定也要跟着移位。"""
        events = [{"seq": 5}, {"seq": 7}]
        out = WorkflowEventRepository.check_contiguous(events, from_seq=5)
        assert out["missing"] == [6]


class TestApprovalBinding:
    """审批绑定的是**具体输入**，不是动作。"""

    def test_input_hash_in_unique_key(self) -> None:
        src = inspect.getsource(WorkflowApprovalRepository.request)
        assert "action_key = :ak" in src
        assert "input_hash = :ih" in src

    def test_check_approved_matches_hash(self) -> None:
        """校验必须按 ``input_hash`` 精确匹配——输入变了就是没批过。"""
        src = inspect.getsource(WorkflowApprovalRepository.check_approved)
        assert "input_hash = :ih" in src

    def test_no_approval_vs_not_approved(self) -> None:
        """两种失败要能区分，便于前端提示。"""
        src = inspect.getsource(WorkflowApprovalRepository.check_approved)
        assert '"no_approval"' in src
        assert '"not_approved"' in src
        assert '"expired"' in src

    def test_self_approval_blocked(self) -> None:
        """**不能自我审批**——自己审自己等于没有审批。"""
        src = inspect.getsource(WorkflowApprovalRepository.decide)
        assert "requested_by <> :decider" in src
        assert "AUTH_SELF_APPROVAL_DENIED" in src

    def test_expired_cannot_decide(self) -> None:
        src = inspect.getsource(WorkflowApprovalRepository.decide)
        assert "expires_at > :__now" in src

    def test_decide_only_from_pending(self) -> None:
        src = inspect.getsource(WorkflowApprovalRepository.decide)
        assert "status = 'pending'" in src

    def test_expire_stale_only_pending(self) -> None:
        src = inspect.getsource(WorkflowApprovalRepository.expire_stale)
        assert "status = 'pending' AND expires_at <= :now" in src


class TestAttempts:
    def test_two_unique_keys_covered(self) -> None:
        """``(tenant, run_id, attempt_no)`` 与 ``(tenant, run_id, lease_epoch)``
        双保险——同一 attempt_no 不能开两次，同一 epoch 也不能。"""
        src = inspect.getsource(WorkflowAttemptRepository.begin)
        assert "attempt_no" in src
        assert "lease_epoch" in src

    def test_attempt_no_positive(self) -> None:
        src = inspect.getsource(WorkflowAttemptRepository.begin)
        assert "attempt_no 必须 >= 1" in src

    def test_heartbeat_only_running(self) -> None:
        src = inspect.getsource(WorkflowAttemptRepository.heartbeat)
        assert "status = 'running'" in src

    def test_lost_threshold_uses_heartbeat(self) -> None:
        """失联判定看 ``heartbeat_at`` 而不是 ``started_at``。

        长任务也可能活着，用 started_at 会误判。
        """
        src = inspect.getsource(WorkflowAttemptRepository.list_lost)
        assert "heartbeat_at < :th" in src
        assert "status = 'running'" in src

    def test_safe_error_separate_from_code(self) -> None:
        """``error_code``（短枚举）与 ``safe_error``（长文本）分开。

        长错误串塞进 32 字符的枚举列会截断成乱码。
        """
        src = inspect.getsource(WorkflowAttemptRepository.finish)
        assert "error_code[:32]" in src
        assert "safe_error[:1024]" in src

    def test_finish_cannot_set_running(self) -> None:
        src = inspect.getsource(WorkflowAttemptRepository.finish)
        assert 'status == "running"' in src


class TestEnums:
    def test_run_status_is_contract_12_states(self) -> None:
        """`03` §3.1 的 12 态，一个不多一个不少。"""
        assert RUN_STATUS == {
            "created",
            "awaiting_reservation",
            "queued",
            "running",
            "waiting_approval",
            "retrying",
            "finalizing",
            "cancel_requested",
            "unknown",
            "succeeded",
            "failed",
            "cancelled",
        }

    def test_dead_is_internal_not_a_public_state(self) -> None:
        """``dead`` 不在契约 12 态里——只能作为内部运维标记。"""
        assert "dead" not in RUN_STATUS
        assert RUN_STATUS_INTERNAL == {"dead"}

    def test_run_terminal(self) -> None:
        assert RUN_TERMINAL == {"succeeded", "failed", "cancelled", "dead"}

    def test_terminal_excludes_running(self) -> None:
        assert "running" not in RUN_TERMINAL
        assert "queued" not in RUN_TERMINAL

    def test_every_state_has_a_transition_row(self) -> None:
        """每个状态都要在转换表里有行——漏行等于「该态永不可离开」。"""
        assert set(RUN_TRANSITIONS) == RUN_STATUS | RUN_STATUS_INTERNAL

    def test_terminal_states_have_no_outgoing_edge(self) -> None:
        for st in RUN_TERMINAL:
            assert RUN_TRANSITIONS[st] == frozenset(), st

    def test_transition_targets_are_known_states(self) -> None:
        known = RUN_STATUS | RUN_STATUS_INTERNAL
        for src, dsts in RUN_TRANSITIONS.items():
            assert dsts <= known, src


class TestRunTransitionTable:
    """`03` §3.1 的转换表必须**真的拦住**非法转换。"""

    def test_created_leads_to_reservation_or_queued(self) -> None:
        assert assert_run_transition("created", "awaiting_reservation")
        assert assert_run_transition("created", "queued")
        with pytest.raises(ConflictError):
            assert_run_transition("created", "succeeded")

    def test_queued_cannot_jump_to_succeeded(self) -> None:
        with pytest.raises(ConflictError):
            assert_run_transition("queued", "succeeded")

    def test_finalizing_is_the_only_way_to_succeed(self) -> None:
        """契约主路径 ``running → finalizing → succeeded``。"""
        assert assert_run_transition("running", "finalizing")
        assert assert_run_transition("finalizing", "succeeded")

    def test_cancel_requested_is_not_cancelled(self) -> None:
        """契约：``cancel_requested`` 不是 ``cancelled``。"""
        with pytest.raises(ConflictError):
            assert_run_transition("cancel_requested", "cancelled")
        assert assert_run_transition("cancel_requested", "finalizing")

    def test_terminal_cannot_revive(self) -> None:
        for term in ("succeeded", "failed", "cancelled"):
            for dst in RUN_STATUS:
                with pytest.raises(ConflictError):
                    assert_run_transition(term, dst)

    def test_unknown_only_via_reconciler_edges(self) -> None:
        assert assert_run_transition("unknown", "finalizing")
        with pytest.raises(ConflictError):
            assert_run_transition("unknown", "succeeded")

    def test_unknown_status_rejected(self) -> None:
        with pytest.raises(ValidationError):
            assert_run_transition("created", "nope")
        with pytest.raises(ValidationError):
            assert_run_transition("nope", "queued")

    def test_finish_sources_are_paired(self) -> None:
        assert set(RUN_FINISH_SOURCES) == {"running", "finalizing"}

    def test_step_status(self) -> None:
        assert STEP_STATUS == {
            "pending", "running", "succeeded", "failed", "skipped",
        }

    def test_attempt_status(self) -> None:
        assert ATTEMPT_STATUS == {
            "running", "succeeded", "failed", "timeout", "lost",
        }

    def test_approval_status(self) -> None:
        assert APPROVAL_STATUS == {
            "pending", "approved", "rejected", "expired", "cancelled",
        }


class TestDueScan:
    def test_uses_index_order(self) -> None:
        """扫描顺序必须匹配 ``idx(status, next_attempt_at, priority, run_id)``。

        顺序不一致时索引会用不上，全表扫。
        """
        src = inspect.getsource(WorkflowRunRepository.list_due)
        assert "ORDER BY priority DESC, next_attempt_at, run_id" in src

    def test_only_queued(self) -> None:
        src = inspect.getsource(WorkflowRunRepository.list_due)
        assert "status IN ('queued', 'retrying')" in src
        assert "next_attempt_at <= :now" in src
