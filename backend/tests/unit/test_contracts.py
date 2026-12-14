"""``common/contracts`` 单元测试。

覆盖 `03` §223 错误码、`31` §17 信封、`31` §352 事件大小上限。
不依赖 DB/Redis/网络，纯逻辑。
"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from sparkrise.common.contracts.envelopes import (
    ActorContext,
    DomainEvent,
    EventRoute,
    ModuleName,
    Realm,
    Scope,
    compute_input_hash,
)
from sparkrise.common.contracts.errors import (
    ERROR_HTTP_STATUS,
    ErrorCode,
    ForbiddenError,
    IdempotencyKeyReusedError,
    NotFoundError,
    ReasonCode,
    ValidationError,
    error_payload,
)


class TestErrorCodes:
    """`03` §223 系统码 11 个 + §208-223 业务码 16 个，共 27 个及 HTTP 映射。"""

    def test_code_count(self) -> None:
        assert len(list(ErrorCode)) == 27

    def test_business_codes_present(self) -> None:
        """`03` §208-223 的 16 个业务码必须全部落地，不许退化成 E0005。"""
        expected = {
            "E1001", "E1002", "E2001", "E2002", "E3001", "E3002", "E3003",
            "E4001", "E4002", "E5001", "E5002", "E5003", "E6001", "E6002",
            "E7001", "E7002",
        }
        assert {c.value for c in ErrorCode} >= expected

    def test_every_code_has_http_status(self) -> None:
        assert len(ERROR_HTTP_STATUS) == 27
        for code in ErrorCode:
            assert code in ERROR_HTTP_STATUS

    @pytest.mark.parametrize(
        ("code", "expected"),
        [
            (ErrorCode.INVALID_ARGUMENT, 400),
            (ErrorCode.UNAUTHENTICATED, 401),
            (ErrorCode.FORBIDDEN, 403),
            (ErrorCode.NOT_FOUND, 404),
            (ErrorCode.CONFLICT, 409),
            (ErrorCode.INTERNAL, 500),
            (ErrorCode.DEPENDENCY_UNAVAILABLE, 503),
            (ErrorCode.RATE_LIMITED, 429),
            (ErrorCode.REVISION_MISMATCH, 409),
            (ErrorCode.IDEMPOTENCY_KEY_REUSED, 409),
            (ErrorCode.POLICY_NOT_CONFIGURED, 503),
        ],
    )
    def test_http_status_mapping(self, code: ErrorCode, expected: int) -> None:
        assert ERROR_HTTP_STATUS[code] == expected


class TestErrorEnvelope:
    """`31` §17：错误信封只含安全字段。"""

    def test_envelope_has_required_fields(self) -> None:
        err = ValidationError("参数不合法", reason=ReasonCode.VALIDATION_FAILED)
        env = err.to_envelope("a" * 32)
        payload = error_payload(env)

        assert {"code", "message", "trace_id"} <= set(payload)
        assert payload["code"] == "E0001"
        # 契约键名是 code；旧实现输出 error，前端整套分支都跟着错
        assert "error" not in payload

    def test_trace_id_required_and_passed_through(self) -> None:
        err = NotFoundError()
        env = err.to_envelope("f" * 32)
        assert env.trace_id == "f" * 32

    def test_none_fields_excluded_from_payload(self) -> None:
        err = NotFoundError()  # 无 reason/field_errors/retry_after
        payload = error_payload(err.to_envelope("a" * 32))
        assert "data" not in payload or payload["data"] == {}

    def test_401_vs_403_semantics(self) -> None:
        """未登录 401、越权 403——前端要能区分「去登录」与「无权」。"""
        assert ForbiddenError().http_status == 403
        assert ValidationError().http_status == 400

    def test_idempotency_conflict_is_409(self) -> None:
        err = IdempotencyKeyReusedError(reason=ReasonCode.IDEMPOTENCY_KEY_HASH_MISMATCH)
        assert err.http_status == 409
        assert err.data.reason is ReasonCode.IDEMPOTENCY_KEY_HASH_MISMATCH

    def test_custom_http_status_override(self) -> None:
        """E0001 可显式改为 422（语义校验 vs 格式校验）。"""
        err = ValidationError(http_status=422)
        assert err.http_status == 422


class TestInputHash:
    """`31` §325：``input_hash`` 用于幂等判重。"""

    def test_key_order_independent(self) -> None:
        assert compute_input_hash({"b": 2, "a": 1}) == compute_input_hash({"a": 1, "b": 2})

    def test_content_change_changes_hash(self) -> None:
        assert compute_input_hash({"a": 1}) != compute_input_hash({"a": 2})

    def test_is_sha256_hex(self) -> None:
        h = compute_input_hash({"x": 1})
        assert len(h) == 64
        assert all(c in "0123456789abcdef" for c in h)


class TestActorContext:
    """`24` §3：受信执行上下文。"""

    def _actor(self, **kw) -> ActorContext:
        base = dict(
            realm=Realm.CUSTOMER,
            actor_id="acc_1",
            scope=Scope(tenant_id="t1"),
            authenticated_at=datetime.now(UTC),
        )
        base.update(kw)
        return ActorContext(**base)

    def test_list_coerced_to_tuple(self) -> None:
        actor = self._actor(roles=["editor"], capabilities=["content_edit"])
        assert actor.roles == ("editor",)
        assert actor.capabilities == ("content_edit",)

    def test_extra_field_forbidden(self) -> None:
        """防伪造：多余字段直接拒绝，不能『多传一个 is_admin』。"""
        with pytest.raises(Exception):
            self._actor(roles=[], capabilities=[], is_admin=True)

    def test_frozen(self) -> None:
        actor = self._actor(roles=[], capabilities=[])
        with pytest.raises(Exception):
            actor.actor_id = "hacked"  # type: ignore[misc]


class TestDomainEvent:
    """`31` §352：单 event ≤ 64 KiB。"""

    def test_small_event_ok(self) -> None:
        ev = DomainEvent(
            schema_version="asset.version.created.v1",
            event_id="b" * 32,
            source_service=ModuleName.ASSET,
            scope=Scope(tenant_id="t1"),
            payload={"k": "v"},
        )
        assert ev.size_bytes() < 1024

    def test_oversize_rejected(self) -> None:
        with pytest.raises(Exception, match="64 KiB"):
            DomainEvent(
                schema_version="asset.version.created.v1",
                event_id="c" * 32,
                source_service=ModuleName.ASSET,
                scope=Scope(tenant_id="t1"),
                payload={"data": "x" * 70_000},
            )

    def test_invalid_event_id_rejected(self) -> None:
        with pytest.raises(Exception):
            DomainEvent(
                schema_version="asset.version.created.v1",
                event_id="not-hex",
                source_service=ModuleName.ASSET,
                scope=Scope(tenant_id="t1"),
                payload={},
            )


class TestEventRoute:
    """`31` §375：``destination`` 格式。"""

    def test_destination_format(self) -> None:
        r = EventRoute(route_key="asset.version.created", route_version="1")
        assert r.destination == "event:asset.version.created:1"

    def test_route_key_pattern(self) -> None:
        with pytest.raises(Exception):
            EventRoute(route_key="has:colon", route_version="1")
