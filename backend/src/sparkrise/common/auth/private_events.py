"""Owner-bound private resume cursors; never an authorization credential (31 §25)."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import re
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Callable, Literal

from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator, model_validator

from sparkrise.common.contracts.errors import ForbiddenError, PolicyNotConfiguredError, ReasonCode

PURPOSE = "private-events.v1"
MAX_CURSOR_BYTES = 2048
CURSOR_TTL_SECONDS = 600
MAX_SEQ = 2**64 - 1


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode("ascii").rstrip("=")


def _unb64(value: str) -> bytes:
    if not value or not re.fullmatch(r"[A-Za-z0-9_-]+", value):
        raise ValueError("invalid encoding")
    result = base64.b64decode(value + "=" * (-len(value) % 4), altchars=b"-_", validate=True)
    if _b64(result) != value:
        raise ValueError("noncanonical encoding")
    return result


class PrivateEventKey(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    kid: str = Field(pattern=r"^[A-Za-z0-9_-]{1,64}$")
    status: Literal["active", "verify_only", "revoked"]
    key_b64: SecretStr | None = None
    valid_from: datetime
    valid_until: datetime

    @field_validator("valid_from", "valid_until")
    @classmethod
    def utc(cls, value: datetime) -> datetime:
        if value.tzinfo is None:
            raise ValueError("UTC required")
        return value.astimezone(UTC)

    @model_validator(mode="after")
    def valid_key(self) -> PrivateEventKey:
        if self.valid_until <= self.valid_from:
            raise ValueError("invalid key window")
        if self.status != "revoked" and (self.key_b64 is None or len(_unb64(self.key_b64.get_secret_value())) != 32):
            raise ValueError("independent 256-bit key required")
        return self

    def material(self) -> bytes:
        if self.key_b64 is None or self.status == "revoked":
            raise ValueError("key unavailable")
        return _unb64(self.key_b64.get_secret_value())


class PrivateEventKeyRing(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    schema_version: Literal["private-events-keyring.v1"]
    purpose: Literal["private-events.v1"]
    environment: Literal["dev", "staging", "production"]
    active_kid: str
    keys: tuple[PrivateEventKey, ...] = Field(min_length=1, max_length=8)

    @model_validator(mode="after")
    def unique_active(self) -> PrivateEventKeyRing:
        ids = [key.kid for key in self.keys]
        active = [key.kid for key in self.keys if key.status == "active"]
        if len(ids) != len(set(ids)) or active != [self.active_kid]:
            raise ValueError("one unique active key required")
        material = [key.material() for key in self.keys if key.status != "revoked"]
        if len(material) != len(set(material)):
            raise ValueError("key material must not be reused across kid")
        return self


class CursorBinding(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    tenant_id: str = Field(min_length=1, max_length=150)
    account_id: str = Field(min_length=1, max_length=150)
    conversation_id: str = Field(min_length=1, max_length=150)
    turn_id: str = Field(min_length=1, max_length=150)
    run_id: str = Field(min_length=1, max_length=150)
    privacy_epoch: int = Field(ge=1)


class _Claims(CursorBinding):
    purpose: Literal["private-events.v1"]
    environment: Literal["dev", "staging", "production"]
    seq: str = Field(pattern=r"^(0|[1-9][0-9]{0,19})$")
    iat: int
    exp: int

    @model_validator(mode="after")
    def limits(self) -> _Claims:
        if int(self.seq) > MAX_SEQ or not 0 < self.exp - self.iat <= CURSOR_TTL_SECONDS:
            raise ValueError("invalid cursor range")
        return self


@dataclass(frozen=True)
class ResumePoint:
    seq: int
    expired: bool


class PrivateEventCursors:
    """Reload the local trusted keyring on every operation, including revocation.

    ``load_ring`` is injected by web composition from FileKeyPort; no URL, user
    path, Nacos value, password derivation or ephemeral fallback is accepted.
    """

    def __init__(self, load_ring: Callable[[], str], environment: str, *, now: Callable[[], datetime] | None = None):
        self._load_ring = load_ring
        self._environment = environment
        self._now = now or (lambda: datetime.now(UTC))

    def _ring(self) -> PrivateEventKeyRing:
        try:
            ring = PrivateEventKeyRing.model_validate_json(self._load_ring())
            if ring.environment != self._environment:
                raise ValueError("wrong environment")
            return ring
        except Exception:
            # Suppress validation input/exception context which may contain key bytes.
            raise PolicyNotConfiguredError(message="私有事件密钥不可用", reason=ReasonCode.POLICY_MISSING) from None

    def issue(self, binding: CursorBinding, seq: int, session_expires_at: datetime) -> str:
        now = self._now()
        ring = self._ring()
        key = next(key for key in ring.keys if key.kid == ring.active_kid)
        if session_expires_at.tzinfo is None or not key.valid_from <= now < key.valid_until:
            raise PolicyNotConfiguredError(message="私有事件密钥期限不可用", reason=ReasonCode.POLICY_MISSING)
        issued = int(now.timestamp())
        expires = min(issued + CURSOR_TTL_SECONDS, int(session_expires_at.timestamp()), int(key.valid_until.timestamp()))
        if expires <= issued:
            raise ForbiddenError(message="会话已过期", reason=ReasonCode.AUTH_SESSION_EXPIRED)
        claims = _Claims(**binding.model_dump(), purpose=PURPOSE, environment=ring.environment, seq=str(seq), iat=issued, exp=expires)
        data = json.dumps(claims.model_dump(), separators=(",", ":"), sort_keys=True).encode()
        head = f"pe1.{key.kid}.{_b64(data)}"
        token = f"{head}.{_b64(hmac.digest(key.material(), head.encode('ascii'), hashlib.sha256))}"
        if len(token) > MAX_CURSOR_BYTES:
            raise PolicyNotConfiguredError(message="私有事件游标超限", reason=ReasonCode.POLICY_MISSING)
        return token

    def verify(self, token: str, binding: CursorBinding, session_expires_at: datetime) -> ResumePoint:
        ring = self._ring()
        try:
            if len(token.encode("utf-8")) > MAX_CURSOR_BYTES:
                raise ValueError("oversize")
            prefix, kid, body, mac = token.split(".")
            if prefix != "pe1":
                raise ValueError("wrong version")
            key = next(key for key in ring.keys if key.kid == kid and key.status != "revoked")
            head = f"{prefix}.{kid}.{body}"
            if not hmac.compare_digest(hmac.digest(key.material(), head.encode("ascii"), hashlib.sha256), _unb64(mac)):
                raise ValueError("invalid signature")
            claims = _Claims.model_validate_json(_unb64(body))
            if claims.purpose != PURPOSE or claims.environment != self._environment:
                raise ValueError("wrong purpose")
            if any(getattr(claims, name) != getattr(binding, name) for name in CursorBinding.model_fields):
                raise ValueError("wrong binding")
            now = self._now()
            if session_expires_at.tzinfo is None or claims.iat > int(now.timestamp()) + 5 or claims.iat < int(key.valid_from.timestamp()):
                raise ValueError("invalid issue time")
            if claims.exp > int(key.valid_until.timestamp()):
                raise ValueError("invalid expiration")
            expired = now.timestamp() >= min(claims.exp, key.valid_until.timestamp(), session_expires_at.timestamp())
            return ResumePoint(seq=int(claims.seq), expired=expired)
        except Exception:
            raise ForbiddenError(message="私有事件游标无效", reason=ReasonCode.AUTH_SCOPE_MISSING) from None
