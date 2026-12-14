"""`AS-34` preview_token 的签发与校验。

## 这个令牌是 `AS-34` 与 `AS-35` 之间唯一的安全纽带

`AS-34` 是 dry-run：**不授权、不执行**，只算影响集并要求用户看清。`AS-35`
如果只靠客户端自报的 operation/target 就能执行，那 `AS-34` 就是装饰品——
攻击者可以「预览一个无害的移动，实际提交一次退役」。

所以令牌里**签名固定**六项事实，`AS-35` 逐项比对：

| 比对项 | 防的攻击 |
| --- | --- |
| ``tenant_id`` / ``library_id`` | 拿 A 租户/A 库的令牌去改 B 租户/B 库（跨范围重放） |
| ``actor_id`` | **A 预览、B 执行**：令牌被转发，B 用 A 的影响集结论执行 |
| ``operation`` | 预览的是 ``move_node``，执行的是 ``retire_node``（换动作） |
| ``target_id`` | 预览的是叶子节点，执行的是整棵子树（换目标） |
| ``payload_hash`` | 预览后偷改 payload（如把新父节点换到别的分支） |
| ``expected_tree_revision`` | 预览时树是 v3，执行时树已到 v7——影响集早已失效 |
| ``exp`` | 无限期重放一个十分钟前的结论 |

## 为什么 payload 也进令牌

契约 `31` 的 `AS-35` 入参只有 ``preview_token/command_id/expected_tree_revision``，
没有 payload——证明 payload 必须由令牌携带。同时令牌内再存一份
``payload_hash``（规范化 JSON 的 sha256），用于审计与「客户端重传 payload
时是否被改过」的比对：只 hash 部分字段等于给偷改留门，所以 hash 覆盖
**整个** payload。

## 密钥从哪来

项目没有独立的令牌签名密钥配置项（`common/config/settings.py` 里只有 DSN/
Redis/对象存储口令），而本轮不允许改 `common/`。这里用**只读挂载的 DB 口令**
作签名材料，并用固定用途串做域分离：即使同一个口令还被别的用途使用，
两边算出的 HMAC 也不会互相碰撞。密钥由调用方传入，测试可以直接给常量。
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
from datetime import UTC, datetime, timedelta
from typing import Any

from sparkrise.common.contracts.errors import (
    ConflictError,
    ForbiddenError,
    ReasonCode,
)

#: 契约原文：预览令牌 10 分钟有效
PREVIEW_TTL_SECONDS = 600

#: 令牌版本前缀，换算法时可并存旧令牌
_TOKEN_VERSION = "v1"

#: ``payload_hash`` 覆盖的规范化方式：键排序 + 无空白，跨进程稳定
_CANONICAL = {"sort_keys": True, "separators": (",", ":"), "ensure_ascii": False}

#: 令牌里必须存在的业务声明（缺任何一个都视为伪造）
REQUIRED_CLAIMS: tuple[str, ...] = (
    "tenant_id",
    "library_id",
    "actor_id",
    "operation",
    "target_id",
    "payload_hash",
    "expected_tree_revision",
)


def derive_preview_key(*parts: str) -> bytes:
    """把若干机密材料 + 固定用途串派生成 HMAC 密钥。

    用途串（``asset.hierarchy.preview.v1``）是**域分离**：同一份材料用在别的
    签名场景时不会算出同一个密钥。
    """
    material = "\x1f".join(["asset.hierarchy.preview.v1", *parts])
    return hashlib.sha256(material.encode("utf-8")).digest()


def payload_hash(payload: dict[str, Any]) -> str:
    """payload **全字段**的规范化 sha256（hex）。

    只 hash 一部分字段就留下了「预览后偷改没被 hash 的字段」的后门，
    所以这里不做任何字段白名单。
    """
    raw = json.dumps(payload or {}, **_CANONICAL, default=str)  # type: ignore[arg-type]
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _unb64(text: str) -> bytes:
    pad = "=" * (-len(text) % 4)
    return base64.urlsafe_b64decode(text + pad)


def _sign(body: bytes, key: bytes) -> bytes:
    return hmac.new(key, body, hashlib.sha256).digest()


def sign_preview_token(
    claims: dict[str, Any], *, key: bytes, now: datetime | None = None
) -> tuple[str, datetime]:
    """签发令牌，返回 ``(token, expires_at)``。

    ``exp`` 写进签名体内（不是明文附在尾部），改它必然破坏签名。
    """
    issued = now or datetime.now(UTC)
    expires_at = issued + timedelta(seconds=PREVIEW_TTL_SECONDS)
    body = {
        **claims,
        "iat": int(issued.timestamp()),
        "exp": int(expires_at.timestamp()),
    }
    raw = json.dumps(body, **_CANONICAL).encode("utf-8")  # type: ignore[arg-type]
    token = f"{_TOKEN_VERSION}.{_b64(raw)}.{_b64(_sign(raw, key))}"
    return token, expires_at


def open_preview_token(
    token: str, *, key: bytes, now: datetime | None = None
) -> dict[str, Any]:
    """验签 + 校过期，返回声明。**不做业务比对**（交给 ``verify_claims``）。"""
    parts = token.split(".")
    if len(parts) != 3 or parts[0] != _TOKEN_VERSION:
        raise ForbiddenError(
            message="preview_token 格式非法", reason=ReasonCode.AUTH_SCOPE_MISSING
        )
    try:
        raw = _unb64(parts[1])
        signature = _unb64(parts[2])
    except (ValueError, TypeError):
        raise ForbiddenError(
            message="preview_token 编码非法", reason=ReasonCode.AUTH_SCOPE_MISSING
        ) from None

    # compare_digest：避免逐字节比较泄露签名的匹配前缀
    if not hmac.compare_digest(signature, _sign(raw, key)):
        raise ForbiddenError(
            message="preview_token 签名无效（可能被篡改）",
            reason=ReasonCode.AUTH_SCOPE_MISSING,
        )

    try:
        claims = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise ForbiddenError(
            message="preview_token 正文不可解析", reason=ReasonCode.AUTH_SCOPE_MISSING
        ) from None

    missing = [k for k in REQUIRED_CLAIMS if k not in claims]
    if missing:
        raise ForbiddenError(
            message=f"preview_token 缺少声明 {missing}",
            reason=ReasonCode.AUTH_SCOPE_MISSING,
        )

    current = now or datetime.now(UTC)
    if int(claims.get("exp", 0)) <= int(current.timestamp()):
        # 过期不是「参数错」而是「结论已失效」，用 409 让前端走「重新预览」
        raise ConflictError(
            message="preview_token 已过期（10 分钟），请重新预览",
            reason=ReasonCode.REVISION_CONFLICT,
        )
    return claims


def verify_claims(claims: dict[str, Any], expected: dict[str, Any]) -> None:
    """逐项比对。**任何一项不符就拒绝**，且错因写进 message 便于排查。

    ``expected`` 里为 ``None`` 的项表示「调用方没有声明，跳过比对」——
    但 tenant/library/actor 三项永远由服务端现场取值，不会是 ``None``。
    """
    for field in ("payload_hash", "target_id", "operation"):
        # 「预览 A、执行 B」是这套令牌存在的唯一理由，这两项必须真比对
        want = expected.get(field)
        if want is None:
            continue
        if str(claims[field]) != str(want):
            raise ForbiddenError(
                message=f"preview_token 的 {field} 与请求不符（预览与执行必须是同一意图）",
                reason=ReasonCode.AUTH_SCOPE_MISSING,
            )

    for field in ("tenant_id", "library_id", "actor_id"):
        want = expected.get(field)
        if want is None:
            continue
        if str(claims[field]) != str(want):
            raise ForbiddenError(
                message=f"preview_token 的 {field} 与当前会话不符（跨范围重放被拒）",
                reason=ReasonCode.AUTH_SCOPE_MISSING,
            )

    want_rev = expected.get("expected_tree_revision")
    if want_rev is not None and int(claims["expected_tree_revision"]) != int(want_rev):
        raise ConflictError(
            message="preview_token 依据的树版本与请求不符，请重新预览",
            reason=ReasonCode.REVISION_CONFLICT,
        )
