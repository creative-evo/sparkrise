"""conversation 路由契约测试。

本模块的错**不会报错**，只会悄悄泄露别人的聊天或让用户看到脱敏前的原文，
所以这里断言的都是「不泄露」类的约束：

1. 本人私有：所有查询带 ``owner_account_id``，且取自认证上下文
2. 越权与不存在统一 404（不泄露存在性）
3. ``active_conversation_id`` 唯一 → 连点第二个请求 409
4. 脱敏消息回占位文本而非原文
5. 分页用游标 ``after_seq``，不用 offset
6. 能力撤回后历史读/停止仍可用，但「发起」类动作要 ``conversation_use``
"""

from __future__ import annotations

import ast
import inspect
import re
import textwrap

from pydantic import BaseModel

from sparkrise.modules.conversation.api.routes import conversation


def _code_of(fn) -> str:
    tree = ast.parse(textwrap.dedent(inspect.getsource(fn)))
    node = tree.body[0]
    body = node.body
    if body and isinstance(body[0], ast.Expr) and isinstance(
        getattr(body[0], "value", None), ast.Constant
    ) and isinstance(body[0].value.value, str):
        body = body[1:]
    return "\n".join(ast.unparse(n) for n in body)


def _src() -> str:
    return inspect.getsource(conversation)


class TestRoutesRegistered:
    """覆盖 `03` §2.1 的 CH-01 ~ CH-10（CH-07 SSE 本轮不做）。"""

    def test_expected_paths(self) -> None:
        paths = {(tuple(sorted(r.methods)), r.path) for r in conversation.router.routes}
        base = "/api/v1/conversation/conversations"
        expected = {
            (("GET",), base),                                                      # CH-01
            (("POST",), base),                                                     # CH-01
            (("GET",), f"{base}/{{conversation_id}}"),                              # CH-02
            (("PATCH",), f"{base}/{{conversation_id}}"),                            # CH-02
            (("DELETE",), f"{base}/{{conversation_id}}"),                           # CH-02
            (("GET",), f"{base}/{{conversation_id}}/messages"),                     # CH-03
            (("POST",), f"{base}/{{conversation_id}}/turns"),                       # CH-04
            (
                ("GET",),
                f"{base}/{{conversation_id}}/turns/{{turn_id}}",
            ),                                                                      # CH-05
            (
                ("POST",),
                f"{base}/{{conversation_id}}/turns/{{turn_id}}/cancel",
            ),                                                                      # CH-06
            (
                ("GET",),
                f"{base}/{{conversation_id}}/turns/{{turn_id}}/events",
            ),                                                                      # CH-07
            (("POST",), f"{base}/{{conversation_id}}/quotes"),                      # CH-08
            (("POST",), f"{base}/{{conversation_id}}/copy-previews"),               # CH-09
            (("GET",), f"{base}/{{conversation_id}}/deletion-status"),              # CH-10
        }
        assert expected.issubset(paths)

    def test_ch07_sse_registered(self) -> None:
        """`CH-07` 是 SSE，注册在同一 router 下。"""
        route = next(
            r for r in conversation.router.routes if r.path.endswith("/events")
        )
        assert "GET" in route.methods
        # SSE 不声明 response_model（StreamingResponse 没有 JSON 模型）
        assert getattr(route, "response_model", None) is None

    def test_turn_create_and_cancel_are_202(self) -> None:
        for suffix in ("/turns", "/cancel"):
            route = next(r for r in conversation.router.routes if r.path.endswith(suffix))
            assert route.status_code == 202, suffix

    def test_create_conversation_is_201(self) -> None:
        route = next(
            r for r in conversation.router.routes
            if r.path.endswith("/conversations") and "POST" in r.methods
        )
        assert route.status_code == 201

    def test_delete_is_202_not_200(self) -> None:
        """`03` §11：删除是**异步清理**，202 精确表达「已受理、未完成」。"""
        route = next(r for r in conversation.router.routes if "DELETE" in r.methods)
        assert route.status_code == 202


class TestOwnerScope:
    """**会话是本人私有，所有权永不转让。**"""

    def test_scope_reads_request_state(self) -> None:
        src = _code_of(conversation.current_scope)
        assert re.search(r"getattr\(request\.state, .auth.", src)

    def test_scope_reads_actor(self) -> None:
        src = _code_of(conversation.current_scope)
        assert re.search(r"getattr\(auth, ['\"]actor['\"]", src)
        assert re.search(r"getattr\(actor, ['\"]actor_id['\"]", src)

    def test_no_owner_in_request_models(self) -> None:
        """`03` §11：「owner 字段不接受客户端赋值」。"""
        for name, obj in vars(conversation).items():
            if not (isinstance(obj, type) and issubclass(obj, BaseModel)):
                continue
            if not obj.__module__.startswith("sparkrise.modules.conversation.api"):
                continue
            fields = set(getattr(obj, "model_fields", {}))
            for bad in ("owner_account_id", "tenant_id", "account_id"):
                assert bad not in fields, f"{name} 含 {bad} 字段"

    def test_all_child_routes_verify_owner(self) -> None:
        """每个子资源路由都先过 ``_load_conversation``（含 owner 校验）。"""
        for fn in (
            conversation.get_conversation,
            conversation.patch_conversation,
            conversation.delete_conversation,
            conversation.list_messages,
            conversation.create_turn,
            conversation.get_turn,
            conversation.cancel_turn,
            conversation.request_conversation_quote,
            conversation.create_copy_preview,
            conversation.get_deletion_status,
        ):
            src = _code_of(fn)
            assert any(name in src for name in ("_load_conversation", "read_observation", "stream_observation")), fn.__name__

    def test_load_conversation_uses_owner_scoped_repo(self) -> None:
        src = _code_of(conversation._load_conversation)
        assert "get_for_owner" in src
        assert "owner_account_id=" in src

    def test_list_scoped_by_owner_in_sql(self) -> None:
        """列表在 SQL 里过滤 owner，不是取回后再比对。"""
        src = _code_of(conversation.list_conversations)
        assert "list_for_owner" in src
        assert "owner_account_id=scope.account_id" in src

    def test_messages_scoped_by_owner_in_sql(self) -> None:
        src = _code_of(conversation.list_messages)
        assert "owner_account_id = :o" in src

    def test_cross_user_is_404_not_403(self) -> None:
        """越权与不存在统一 404，否则能用状态码差异枚举别人的会话。"""
        src = _code_of(conversation._load_conversation)
        assert "NotFoundError" in src
        assert "ForbiddenError" not in src


class TestUniquenessSlot:
    """`active_conversation_id` 唯一 → 同时只能一轮在跑。"""


    def test_slot_conflict_reason_registered(self) -> None:
        from sparkrise.common.contracts.errors import ReasonCode

        assert ReasonCode.CALL_SLOT_OCCUPIED.value == "CALL_SLOT_OCCUPIED"


    def test_turn_uses_server_context(self) -> None:
        """`03` §2.1：「不收 owner/history 数组」——历史由服务端固定前缀构造。"""
        fields = set(conversation.TurnCreateRequest.model_fields)
        assert "history" not in fields
        assert "messages" not in fields
        assert "context_message_ids" not in fields


class TestRedaction:
    """脱敏后不删行，但**绝不回原文**。"""

    def test_redacted_returns_placeholder(self) -> None:
        src = _code_of(conversation.list_messages)
        assert "REDACTED_PLACEHOLDER" in src
        assert re.search(r'== "redacted"', src) or re.search(r"== 'redacted'", src)

    def test_placeholder_is_not_raw_text(self) -> None:
        assert "[" in conversation.REDACTED_PLACEHOLDER
        assert conversation.REDACTED_PLACEHOLDER != "[REDACTED]"

    def test_system_and_tool_roles_filtered(self) -> None:
        """`03` §2.1 CH-03：「无 system/tool/思维链」。"""
        src = _code_of(conversation.list_messages)
        assert "role IN ('user', 'assistant')" in src

    def test_streaming_messages_hidden(self) -> None:
        src = _code_of(conversation.list_messages)
        assert "status <> 'streaming'" in src

    def test_copy_preview_refuses_redacted(self) -> None:
        src = _code_of(conversation.create_copy_preview)
        assert "redacted" in src
        assert "ConflictError" in src


class TestCursorPagination:
    def test_messages_use_after_seq(self) -> None:
        src = _code_of(conversation.list_messages)
        assert "after_seq" in src
        assert "seq > :after" in src
        assert "offset" not in src

    def test_conversations_use_after_seq(self) -> None:
        src = _code_of(conversation.list_conversations)
        assert "after_seq" in src
        assert "next_cursor" in src
        assert "offset" not in src

    def test_message_page_returns_next_cursor(self) -> None:
        """`next_cursor` 就是本批最后一行的 ``seq``，前端直接续拉。"""
        assert "next_cursor" in conversation.MessagePage.model_fields
        assert "next_after_seq" not in conversation.MessagePage.model_fields

    def test_conversation_cursor_is_documented_as_non_seq(self) -> None:
        """会话表没有 seq 列，硬用整数游标会静默漏行——注释必须说清。"""
        doc = conversation.list_conversations.__doc__ or ""
        assert "会话表没有 seq 列" in doc

    def test_conversation_cursor_declared_opaque(self) -> None:
        """游标格式是服务端实现细节，前端不得解析/构造。"""
        doc = conversation.list_conversations.__doc__ or ""
        assert "不透明游标" in doc
        assert "不得解析或构造" in doc


class TestCapabilityRules:
    """`03` §11：只有「发起」类动作要 ``conversation_use``。"""

    def test_initiating_actions_require_capability(self) -> None:
        for fn in (
            conversation.create_conversation,
            conversation.create_turn,
            conversation.request_conversation_quote,
            conversation.create_copy_preview,
        ):
            assert re.search(
                r"scope\.require\(.conversation_use.\)", _code_of(fn)
            ), fn.__name__

    def test_history_and_stop_do_not_require_capability(self) -> None:
        """`03` §11 原文：历史读/改标题/归档/删除/停止**不因该能力撤回而拒绝**。"""
        for fn in (
            conversation.list_conversations,
            conversation.get_conversation,
            conversation.patch_conversation,
            conversation.delete_conversation,
            conversation.list_messages,
            conversation.get_turn,
            conversation.cancel_turn,
            conversation.get_deletion_status,
        ):
            src = _code_of(fn)
            assert "conversation_use" not in src, fn.__name__


class TestQuotingAndMoney:
    """钱相关：不许猜价、不许伪报退款。"""

    def test_quotes_refuse_without_policy(self) -> None:
        """`03` §11：价格未验证 → 拒真付费，不能套视频价格/猜 0 点。"""
        src = _code_of(conversation.request_conversation_quote)
        assert "PolicyNotConfiguredError" in src
        assert "POLICY_MISSING" in src


    def test_turn_does_not_touch_budget(self) -> None:
        """路由层不得直接改预算/积分账户——一切走 orchestrator 内部命令。"""
        src = _code_of(conversation.create_turn)
        for forbidden in ("settle", "change_points", "BudgetAccount", "reserve_amount"):
            assert forbidden not in src, forbidden

    def test_cancel_does_not_claim_refund(self) -> None:
        """`03` §2.1 CH-06：「不伪报退款」。"""
        src = _code_of(conversation.cancel_turn)
        assert "refund" not in src.lower()
        assert "对账" in inspect.getsource(conversation.cancel_turn)

    def test_cancel_releases_slot(self) -> None:
        src = _code_of(conversation.cancel_turn)
        assert "turn_repo.finish" in src
        assert re.search(r"status=.\"cancelled\"|status='cancelled'", src)

    def test_cancel_is_idempotent(self) -> None:
        src = _code_of(conversation.cancel_turn)
        assert "succeeded" in src and "cancelled" in src
        assert "未做改动" in inspect.getsource(conversation.cancel_turn)


class TestResponseWhitelist:
    def test_all_json_responses_are_models(self) -> None:
        """除 SSE 外，每条路由都声明 ``response_model``。"""
        for r in conversation.router.routes:
            if r.path.endswith("/events"):
                continue
            assert getattr(r, "response_model", None) is not None, r.path

    def test_models_forbid_extra(self) -> None:
        for name, obj in vars(conversation).items():
            if not (isinstance(obj, type) and issubclass(obj, BaseModel)):
                continue
            if obj is BaseModel:
                continue
            if not obj.__module__.startswith("sparkrise.modules.conversation.api"):
                continue
            cfg = getattr(obj, "model_config", {})
            assert cfg.get("extra") == "forbid", f"{name} 未 forbid extra"

    def test_conversation_view_hides_internal_fields(self) -> None:
        fields = set(conversation.ConversationView.model_fields)
        assert "scope_snapshot" not in fields
        assert "privacy_epoch" not in fields
        assert "purge_after" not in fields

    def test_turn_view_hides_tooling(self) -> None:
        """`03` §2.1 CH-05：「不返回工具栈」。"""
        fields = set(conversation.TurnView.model_fields)
        for bad in (
            "context_message_ids",
            "context_hash",
            "configuration_refs",
            "run_id",
            "accepted_privacy_epoch",
        ):
            assert bad not in fields, bad

    def test_deletion_status_has_no_body(self) -> None:
        """`03` §2.1 CH-10：「无已删正文」。"""
        fields = set(conversation.DeletionStatusView.model_fields)
        assert "content_text" not in fields
        assert "messages" not in fields
        assert "body_readable" in fields

    def test_copy_token_carries_no_plaintext(self) -> None:
        """`03` §11：「原文不放可外传 URL/token」。"""
        fields = set(conversation.CopyPreviewResponse.model_fields)
        assert "selected_text" not in fields
        assert "selected_text_hash" in fields
        assert "copy_token" in fields


class TestDeletion:
    def test_delete_is_soft_with_purge_window(self) -> None:
        src = _code_of(conversation.delete_conversation)
        assert "soft_delete" in src
        assert "_require_revision(request)" in src

    def test_deleted_conversation_not_readable(self) -> None:
        """`03` §11：「删即拒读正文」。"""
        src = _code_of(conversation._load_conversation)
        assert "allow_deleted" in src
        assert "NotFoundError" in src

    def test_deletion_status_readable_after_delete(self) -> None:
        """删除后唯独本接口还要能查，否则用户不知道清理到哪一步。"""
        src = _code_of(conversation.get_deletion_status)
        assert "allow_deleted=True" in src

    def test_delete_returns_202_with_deleted_at(self) -> None:
        route = next(
            r for r in conversation.router.routes if "DELETE" in r.methods
        )
        assert route.status_code == 202
        assert "deleted_at" in conversation.DeleteConversationResponse.model_fields

    def test_retention_note_denies_full_backup_deletion(self) -> None:
        """`03` §11：**非删除所有备份承诺**。合规表述必须原话落到响应里。"""
        assert "不承诺已同步删除所有备份" in conversation.RETENTION_NOTE
        assert "retention_note" in conversation.DeleteConversationResponse.model_fields
        src = _code_of(conversation.delete_conversation)
        assert "RETENTION_NOTE" in src

    def test_retention_note_not_softened(self) -> None:
        """不许写成「已彻底删除」这类过度承诺。"""
        assert "彻底删除" not in conversation.RETENTION_NOTE
        assert "已删除所有" not in conversation.RETENTION_NOTE


class TestSseDelegation:
    def test_private_route_keeps_parent_turn_binding(self):
        src = _code_of(conversation.stream_turn_events)
        assert "stream_observation" in src
        assert "conversation_id=conversation_id" in src and "turn_id=turn_id" in src

    def test_turn_snapshot_uses_owner_port_and_cursor_header(self):
        src = _code_of(conversation.get_turn)
        assert "read_observation" in src and "cursor_header" in src

    # Former numeric/message-derived replay and >8KiB tests are retired.
    # Real transport/security behavior is in test_observation_stream.py.


class TestCsrf:
    """`CH-06` 输入要点含 CSRF——由全局中间件统一校验，不在路由重复实现。"""

    def test_csrf_middleware_covers_all_unsafe_methods(self) -> None:
        from sparkrise.app.middleware.csrf import UNSAFE_METHODS

        assert {"POST", "PATCH", "DELETE"}.issubset(UNSAFE_METHODS)

    def test_conversation_paths_not_exempt(self) -> None:
        from sparkrise.app.middleware.csrf import CSRF_EXEMPT

        assert not any(
            p.startswith("/api/v1/conversation") for p in CSRF_EXEMPT
        ), "会话路由不得豁免 CSRF"
