"""Outbox 投递器契约测试。

真库 21 项验证已在 WL-154 完成（`/tmp/e2e_disp.py`）。
"""

from __future__ import annotations

import ast
import inspect
import re
import textwrap

import pytest

from sparkrise.runtime.control import ModuleName
from sparkrise.runtime.outbox_dispatch import (
    CeleryTransport,
    DispatchResult,
    InMemoryTransport,
    MultiModuleDispatcher,
    OutboxDispatcher,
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


class TestTransportProtocol:
    """投递通道是**注入**的，不是内置的。"""

    def test_dispatcher_takes_transport(self) -> None:
        sig = inspect.signature(OutboxDispatcher.__init__)
        assert "transport" in sig.parameters

    def test_transport_has_send(self) -> None:
        assert hasattr(InMemoryTransport, "send")

    def test_one_dispatcher_per_module(self) -> None:
        """每个模块一个实例（表名由模块前缀决定）。"""
        d = OutboxDispatcher(ModuleName.PLAN, transport=InMemoryTransport())
        assert d.repo.table == "plan_outbox_event"

    def test_all_nine_modules_supported(self) -> None:
        for m in ModuleName:
            d = OutboxDispatcher(m, transport=InMemoryTransport())
            assert d.repo.table == f"{m.value}_outbox_event"


class TestThreeSteps:
    """三步不可省：claim → send → mark。"""

    def test_claims_before_sending(self) -> None:
        src = _code_of(OutboxDispatcher.dispatch_once)
        assert src.index("claim_batch(") < src.index(".send(")

    def test_marks_sent_after_send(self) -> None:
        """**投递成功必须立刻 ``mark_sent``**。

        漏了的话事件停在 ``sending``，租约过期后被 scan_ports
        收回 ``pending``，于是**重复投递**。
        """
        src = _code_of(OutboxDispatcher.dispatch_once)
        assert src.index(".send(") < src.index("mark_sent(")

    def test_marks_failed_on_exception(self) -> None:
        src = _code_of(OutboxDispatcher.dispatch_once)
        assert "except Exception" in src
        assert "mark_failed(" in src

    def test_lease_token_field_name(self) -> None:
        """**字段名是 ``lease_token``**，不是 ``delivery_lease_token``。

        ``delivery_lease_token`` 是列名，``claim_batch`` 返回时改名了。
        用错字段名会让 ``mark_sent`` 报「租约已失效」。
        """
        src = _code_of(OutboxDispatcher.dispatch_once)
        assert re.search(r"msg\.get\(.lease_token.\)", src)
        assert not re.search(r"msg\.get\(.delivery_lease_token.\)", src)

    def test_marks_only_own_lease(self) -> None:
        """标记时带 token——否则可能标记掉别人领取的那条。"""
        src = _code_of(OutboxDispatcher.dispatch_once)
        assert "lease_token=token" in src


class TestFailureHandling:
    def test_single_failure_does_not_block(self) -> None:
        """单条失败只标记它自己，继续处理后面。

        一条毒消息不能阻塞整个队列。
        """
        src = _code_of(OutboxDispatcher.dispatch_once)
        # 失败分支里有 continue
        assert "continue" in src

    def test_dead_counted(self) -> None:
        """``mark_failed`` 返回新状态，需据此统计 dead。"""
        src = _code_of(OutboxDispatcher.dispatch_once)
        assert re.search(r"new_status == .dead.", src)

    def test_transport_must_raise_not_return_false(self) -> None:
        """协议要求「失败必须抛异常」。

        返回 False 的接口容易被调用方忽略，变成静默丢消息。
        """
        src = inspect.getsource(InMemoryTransport)
        assert "raise RuntimeError" in src


class TestBounded:
    def test_dispatch_once_has_limit(self) -> None:
        sig = inspect.signature(OutboxDispatcher.dispatch_once)
        assert sig.parameters["limit"].default == 50

    def test_until_empty_has_max_batches(self) -> None:
        """**必须有 ``max_batches``**：否则持续生产事件的系统会让
        这一轮永不结束，饿死其它扫描类型。
        """
        sig = inspect.signature(OutboxDispatcher.dispatch_until_empty)
        assert sig.parameters["max_batches"].default == 20

    def test_until_empty_breaks_when_drained(self) -> None:
        src = _code_of(OutboxDispatcher.dispatch_until_empty)
        assert "if r.claimed == 0" in src
        assert "break" in src


class TestMultiModule:
    def test_modules_independent(self) -> None:
        """一个模块失败不拖停其它模块。"""
        src = _code_of(MultiModuleDispatcher.dispatch_all)
        assert "except Exception" in src
        assert "continue" not in src  # 是循环体末尾，不需要 continue

    def test_default_all_nine(self) -> None:
        d = MultiModuleDispatcher(transport=InMemoryTransport())
        assert len(d.modules) == 9

    def test_returns_per_module(self) -> None:
        src = _code_of(MultiModuleDispatcher.dispatch_all)
        assert "out[m.value]" in src


class TestCeleryTransport:
    def test_uses_send_task(self) -> None:
        """``send_task`` 不等结果——Outbox 是「投出去就行」。"""
        src = _code_of(CeleryTransport.send)
        assert "send_task" in src

    def test_uses_to_thread(self) -> None:
        """Celery 的 ``send_task`` 是同步的，必须 ``to_thread``
        避免阻塞事件循环。
        """
        src = _code_of(CeleryTransport.send)
        assert "to_thread" in src

    def test_destination_is_task_name(self) -> None:
        src = _code_of(CeleryTransport.send)
        assert "destination" in src


class TestAtLeastOnce:
    def test_docstring_states_at_least_once(self) -> None:
        """必须明说「至少一次」，让消费方知道要去重。

        投递成功但标记前崩溃 → 租约过期 → 重新投递 → 收到两次。
        这是设计选择（宁可重复不能丢），消费方必须用 Inbox 去重。
        """
        src = inspect.getsource(
            __import__(
                "sparkrise.runtime.outbox_dispatch",
                fromlist=["x"],
            )
        )
        assert "至少一次" in src
        assert "Inbox" in src or "去重" in src


class TestResultDataclass:
    def test_defaults_zero(self) -> None:
        r = DispatchResult()
        assert r.claimed == 0 and r.sent == 0 and r.failed == 0 and r.dead == 0

    def test_fields(self) -> None:
        r = DispatchResult(claimed=3, sent=2, failed=1, dead=0)
        assert r.claimed == 3
