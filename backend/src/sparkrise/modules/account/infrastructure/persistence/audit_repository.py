"""安全审计写入（``account_security_audit``）。

依据：
- `26` DBT-010：安全操作审计（不可变记录）
- `31` §18.3：行级 action visibility 与脱敏字段
- `37` §13.1：日志**禁入**业务正文/密钥；审计表也只放 ``safe_metadata``

## 关键约束

1. **不可变**：只 INSERT，不 UPDATE/DELETE。``revision`` 恒为 1。
2. **``safe_metadata`` 只放安全字段**：不含口令、token、业务正文。
3. **失败不阻断主流程**：审计写失败时记日志但不抛——不能因为审计
   写不进就让用户登不上。但**必须告警**，否则等于审计功能失效。
4. **``trace_id`` 必填**：串起日志与审计。

## 为什么不复用 ``log``

日志是**流动**的（轮转、可能被采集后丢弃）；审计是**账本**（长期留存、
可查询、可按 actor/action 过滤）。两者用途不同，不能互相替代。
"""

from __future__ import annotations

import hashlib
import json
import secrets
from datetime import UTC, datetime
from enum import StrEnum
from typing import TYPE_CHECKING, Any

from sqlalchemy import text

from sparkrise.common.observability.logging import get_logger, log_extra

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

log = get_logger("account.audit")


class ActorType(StrEnum):
    """``actor_type`` 允许值（`26` DBT-010）。"""

    CUSTOMER = "customer"
    PLATFORM = "platform"
    SERVICE = "service"
    SYSTEM = "system"
    ANONYMOUS = "anonymous"


class Decision(StrEnum):
    """``decision`` 允许值。"""

    ALLOW = "allow"
    DENY = "deny"


#: 本模块使用的 action 常量（**固定注册**，不用自由字符串）
class AuditAction(StrEnum):
    LOGIN_SUCCESS = "account.login.success"
    LOGIN_FAILED = "account.login.failed"
    LOGIN_RATE_LIMITED = "account.login.rate_limited"
    #: 登录限流依赖缺失/故障：fail-closed 拒绝登录（503），不是普通限流
    LOGIN_LIMITER_UNAVAILABLE = "account.login.limiter_unavailable"
    #: 自助注册被 IP 维度限流拒绝（与 ``LOGIN_RATE_LIMITED`` 并列）
    REGISTRATION_RATE_LIMITED = "account.registration.rate_limited"
    #: 注册限流依赖缺失/故障：fail-closed 拒绝开户（503），不是普通限流
    REGISTRATION_LIMITER_UNAVAILABLE = "account.registration.limiter_unavailable"
    #: 注册失败（唯一冲突/参数非法/内部异常）：可审计分支，不写新注册的业务行
    REGISTRATION_FAILED = "account.registration.failed"
    #: 开户已提交但 asset 侧默认素材库创建失败（不回滚账号，独立留痕）
    REGISTRATION_LIBRARY_FAILED = "account.registration.library_failed"
    LOGOUT = "account.logout"
    SESSION_REVOKED = "account.session.revoked"
    PASSWORD_CHANGED = "account.password.changed"
    INVITATION_ISSUED = "account.invitation.issued"
    INVITATION_CLAIMED = "account.invitation.claimed"
    #: 自助注册（与 ``INVITATION_CLAIMED`` 并列的第二条开户路径）：
    #: **不是**「谁给谁授了权」，而是「这个租户被谁自己开出来了」。
    ACCOUNT_REGISTERED = "account.registered"
    CSRF_REJECTED = "account.csrf.rejected"
    #: `AC-21` 退款申请（资金动作，`UE-audit-02` 补）。**不是出款**——
    #: 出款由渠道回调驱动，此处只记「谁在何时为哪笔订单发起了退款申请」。
    REFUND_REQUESTED = "account.refund.requested"
    #: `25` §20.2 **I2** 首个平台操作员由受审离线 bootstrap 建立。
    #: 与 ``operator.bind``（双人审批）区分：这条是**初始化**，
    #: 审计主体是固定 bootstrap 服务身份，证据是 manifest hash 与两人签署摘要。
    PLATFORM_OPERATOR_BOOTSTRAPPED = "account.platform_operator.bootstrapped"


#: ``reason_code`` 允许值（与错误码体系对齐）
class AuditReason(StrEnum):
    OK = "OK"
    NO_SUCH_ACCOUNT = "NO_SUCH_ACCOUNT"
    BAD_PASSWORD = "BAD_PASSWORD"
    ACCOUNT_DISABLED = "ACCOUNT_DISABLED"
    RATE_LIMITED = "RATE_LIMITED"
    UNIQUE_CONFLICT = "UNIQUE_CONFLICT"
    VALIDATION_FAILED = "VALIDATION_FAILED"
    DEPENDENCY_UNAVAILABLE = "DEPENDENCY_UNAVAILABLE"
    INTERNAL_ERROR = "INTERNAL_ERROR"
    SESSION_EXPIRED = "SESSION_EXPIRED"
    CSRF_INVALID = "CSRF_INVALID"
    SCOPE_MISSING = "SCOPE_MISSING"
    #: bootstrap 的批准证据齐备（两人独立签署同一 manifest hash）
    BOOTSTRAP_MANIFEST_APPROVED = "BOOTSTRAP_MANIFEST_APPROVED"


def _new_event_id() -> str:
    """审计事件 ID：``aud_`` + 24 hex（可读前缀便于人工排查）。"""
    return "aud_" + secrets.token_hex(12)


class AuditRepository:
    """安全审计写入。**只 INSERT**。"""

    async def record(
        self,
        session: AsyncSession,
        *,
        action: AuditAction,
        decision: Decision,
        reason_code: AuditReason,
        trace_id: str,
        tenant_id: str | None = None,
        actor_type: ActorType = ActorType.ANONYMOUS,
        actor_id: str = "anonymous",
        target_type: str = "account",
        target_id: str | None = None,
        metadata: dict[str, Any] | None = None,
        evidence: dict[str, Any] | None = None,
        command_id: str | None = None,
    ) -> str:
        """写一条审计。返回 ``audit_event_id``。

        ``metadata`` 会被**白名单过滤**——只保留已知安全字段，
        防止调用方误传口令/token。

        ## ``command_id``：把审计关联到那条幂等命令（`UE-audit-02`）

        审计表是 **append-only、无更新通道**（写错了补不回来），而审计行原先
        只记了「谁在什么时候做了什么决定」，**关联不到产生它的那条幂等命令**——
        于是「重复提交 / 重放 / 超时后重试」的排查只能靠 `trace_id` 猜。

        `trace_id` **替代不了它**：`trace_id` 跨重试复用，而 `command_id` 才是
        幂等命令的唯一标识。没有它，「一次操作产生三条审计」到底是**三次点击**
        还是**一次重试**，在审计里判定不了。

        默认 `None` 保持向后兼容：不是所有审计都来自带幂等键的写操作
        （登录失败、权限拒绝等也要记）。但**凡是来自幂等写操作的审计都应该传**
        ——见 `logout` 等调用点。
        """
        now = datetime.now(UTC)
        event_id = _new_event_id()
        safe = _filter_safe_metadata(metadata or {})

        # evidence_hash：对关键字段做摘要，便于事后核对未被篡改
        ev_hash = None
        if evidence is not None:
            raw = json.dumps(evidence, sort_keys=True, separators=(",", ":"))
            ev_hash = hashlib.sha256(raw.encode()).digest()

        await session.execute(
            text(
                """
                INSERT INTO account_security_audit (
                    audit_event_id, tenant_id, actor_type, actor_id,
                    service_code, action, target_type, target_id,
                    decision, reason_code, trace_id, command_id,
                    evidence_hash, safe_metadata, occurred_at,
                    created_at, updated_at, revision, target_owner_service
                ) VALUES (
                    :eid, :tid, :atype, :aid,
                    :svc, :action, :ttype, :tid_target,
                    :decision, :reason, :trace, :cmd,
                    :evhash, :meta, :occurred,
                    :created, :updated, 1, 'account'
                )
                """
            ),
            {
                "eid": event_id,
                "tid": tenant_id,
                "atype": actor_type.value,
                "aid": actor_id,
                "svc": "account",
                "action": action.value,
                "ttype": target_type,
                "tid_target": target_id,
                "decision": decision.value,
                "reason": reason_code.value,
                "trace": trace_id,
                "cmd": command_id,
                "evhash": ev_hash,
                "meta": json.dumps(safe, ensure_ascii=False),
                "occurred": now,
                "created": now,
                "updated": now,
            },
        )
        return event_id

    async def record_safely(
        self, session: AsyncSession, **kwargs: Any
    ) -> str | None:
        """``record`` 的容错版本：失败只记日志，**不抛**。

        用于登录等主流程——审计写不进不能阻断用户登录，
        但必须留下告警让运维发现。
        """
        try:
            return await self.record(session, **kwargs)
        except Exception as exc:  # noqa: BLE001
            log.error(
                "审计写入失败（主流程继续）",
                extra=log_extra(
                    event_name="audit.write.failed",
                    error_type=type(exc).__name__,
                    error_site="account.audit",
                ),
            )
            return None


#: ``safe_metadata`` 白名单。**只有这些键会被写入**。
#:
#: 依据 `31` §18.3 与 `37` §13.1：审计只放结构化安全字段，
#: 不放自由文本、口令、token、业务正文。
SAFE_METADATA_KEYS: frozenset[str] = frozenset(
    {
        "client_ip",
        "user_agent_family",
        "account_name_hash",
        "session_id_hash",
        "csrf_present",
        "origin_present",
        "idempotency_key_present",
        "attempt_count",
        "window_seconds",
        "realm",
        "role_code",
        "capability_key",
        "endpoint",
        "method",
        "http_status",
        "event_count",
        # 注册可观测性：仅错误码/异常类型名/库开通状态这类枚举安全值，
        # 不含异常消息、堆栈、口令或账号名原文。
        "error_code",
        "error_type",
        "library_status",
    }
)


def _filter_safe_metadata(metadata: dict[str, Any]) -> dict[str, Any]:
    """白名单过滤。

    **未知键直接丢弃**而不是报错——审计不应因参数多余而失败。
    但会在日志里提示，便于发现调用方写错。
    """
    safe: dict[str, Any] = {}
    dropped: list[str] = []
    for k, v in metadata.items():
        if k in SAFE_METADATA_KEYS:
            # 只接受标量；嵌套对象一律丢弃（可能藏业务正文）
            if isinstance(v, (str, int, float, bool)) or v is None:
                safe[k] = v
            else:
                dropped.append(k)
        else:
            dropped.append(k)
    if dropped:
        log.warning(
            "审计 metadata 含未授权字段，已丢弃",
            extra=log_extra(
                event_name="audit.metadata.dropped",
                error_site="account.audit",
            ),
        )
    return safe


def hash_identifier(value: str) -> str:
    """把账号名/IP 等标识符 hash 化后写入审计（降 PII 暴露面）。

    ``26`` 未要求审计存明文账号名；hash 后仍可关联查询
    （同一账号的多次登录 hash 相同），但无法反查。
    """
    return hashlib.sha256(value.lower().encode()).hexdigest()[:32]
