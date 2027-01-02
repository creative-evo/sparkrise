"""account 积分报价（`AC-12` ``POST /points-quotes``）。

依据 `03` §2 与 `31` §67/§279：

| ID | 方法/路径 | 请求 | 契约要求 |
| --- | --- | --- | --- |
| AC-12 | ``POST /points-quotes`` | ``action``、``mode``、``input_hash``、模型/范围 | 返回定价版本/点数/失效时间和签名摘要；**未配置动作拒绝，不猜免费** |

## 为什么「未配置动作」必须拒绝

这是**资金安全**问题，与 `CH-08`（对话报价）同一做法。三种偷懒都会算错钱：

| 偷懒做法 | 后果 |
| --- | --- |
| 返回 0 点 | 付费功能**免费跑**，预算账户一分不扣，且没人会发现 |
| 套用别的 action 的价格 | 单价错，客户被多扣或少扣，对账时无法解释 |
| 返回「稍后结算」 | 相当于允许先跑后付，超支成事故（`03` §11） |

所以：action（或其 mode）在**已激活的定价策略**里找不到时，
返回 **503 ``E0011`` + ``data.reason=POLICY_MISSING``**，
让前端提示「功能未开通」，而不是让它看起来是免费的。

## 为什么是「报价」而不是「扣点」

``cost_points`` 由策略算，**不接受客户端赋值**（`31` §279）。
真正的扣减走积分冻结/结算（``PointsAccountRepository.reserve_points``），
本接口只签发一份带签名、5 分钟有效的**报价凭据**。
"""

from __future__ import annotations

import hashlib
import hmac
import json
import secrets
from datetime import UTC, datetime, timedelta
from typing import Any

from fastapi import APIRouter, Request
from pydantic import BaseModel, ConfigDict, Field

from sparkrise.common.contracts.errors import (
    DependencyUnavailableError,
    PolicyNotConfiguredError,
    ReasonCode,
)
from sparkrise.modules.account.api.routes.billing import current_scope
from sparkrise.modules.account.infrastructure.persistence.billing_repositories import (
    BusinessPolicyRepository,
)

router = APIRouter(prefix="/api/v1/account", tags=["account"])

#: 计费定价策略键（平台目录注册项，`03` §15 业务 CFG031）。
#:
#: ``account_business_policy`` 按 ``policy_key`` 分版本，客户侧报价固定读这一个：
#: 客户端**不能**自选策略（那等于让它挑价格）。策略体形如::
#:
#:     {"actions": {"video.generate": {"cost_points": 12,
#:                                    "modes": {"draft": {"cost_points": 6}}}},
#:      "quote_ttl_seconds": 300}
QUOTE_POLICY_KEY = "points_quote"

#: 报价有效期（秒）。策略可用 ``quote_ttl_seconds`` 覆盖，但钳在这两个边界内：
#: 太短用户来不及提交，太长等于锁价（政策已变仍按旧价成交）。
QUOTE_TTL_DEFAULT = 300
QUOTE_TTL_MIN = 60
QUOTE_TTL_MAX = 900

#: 签名域分离串。同一份密钥材料用在别处不会算出同一个 key。
_SIGN_PURPOSE = "account.points.quote.v1"


# ---------------------------------------------------------------------------
# DTO
# ---------------------------------------------------------------------------


class PointsQuoteRequest(BaseModel):
    """`31` §67：``action!``、``mode?``、``input_hash!``、``model_version_id?``、``parameters?``。

    ``input_hash`` 由客户端对该次调用的**输入内容**做摘要后给出，
    它参与签名：换了输入就是另一份报价，无法拿 A 的报价去跑 B。
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    action: str = Field(min_length=1, max_length=64)
    mode: str | None = Field(default=None, max_length=32)
    input_hash: str = Field(min_length=1, max_length=128)
    model_version_id: str | None = Field(default=None, max_length=150)
    parameters: dict[str, Any] | None = None


class QuoteView(BaseModel):
    """`31` §279 ``QuoteView``。

    ``cost_points`` / ``pricing_policy_id`` **只由服务端填**；
    ``signature`` 绑定 actor + 当前范围 + 输入摘要，防止报价被挪用。
    """

    model_config = ConfigDict(extra="forbid")

    quote_id: str
    action: str
    cost_points: int
    pricing_policy_id: str
    input_hash: str
    model_version_id: str | None = None
    expires_at: datetime
    signature: str


# ---------------------------------------------------------------------------
# AC-12
# ---------------------------------------------------------------------------


@router.post("/points-quotes", response_model=QuoteView)
async def create_points_quote(
    body: PointsQuoteRequest, request: Request
) -> QuoteView:
    """`AC-12`：按**已激活策略**报价，未配置动作一律 503 ``E0011``。

    不要求能力：只读价格不消耗任何点数，任何已登录的租户成员都可以问价。

    **点数功能关闭（默认）**：报价固定 ``cost_points=0``（不需要先有激活
    策略），调用方据此按「未收费」受理；这是唯一允许 ``0 点`` 的时期，
    策略未配置的拒绝逻辑在开关重新打开后恢复。
    """
    from sparkrise.common.db import session_scope
    from sparkrise.modules.account.infrastructure.adapters.points_port import (
        points_enabled,
    )

    scope = current_scope(request)
    state = request.app.state.sr
    policy_repo = BusinessPolicyRepository()

    if not points_enabled():
        ttl = _ttl_seconds(None)
        expires_at = datetime.now(UTC) + timedelta(seconds=ttl)
        quote_id = "quo_" + secrets.token_hex(12)
        policy_id = "points-disabled"
        signature = _sign_quote(
            request,
            {
                "quote_id": quote_id,
                "action": body.action,
                "mode": body.mode,
                "cost_points": 0,
                "pricing_policy_id": policy_id,
                "policy_version_no": 0,
                "input_hash": body.input_hash,
                "model_version_id": body.model_version_id,
                "actor_id": scope.account_id,
                "tenant_id": scope.tenant_id,
                "workspace_id": scope.workspace_id,
                "exp": int(expires_at.timestamp()),
            },
        )
        return QuoteView(
            quote_id=quote_id,
            action=body.action,
            cost_points=0,
            pricing_policy_id=policy_id,
            input_hash=body.input_hash,
            model_version_id=body.model_version_id,
            expires_at=expires_at,
            signature=signature,
        )

    async with session_scope(state.engine) as db:
        active = await policy_repo.get_active(
            db, policy_key=QUOTE_POLICY_KEY, tenant_id=scope.tenant_id
        )
        await db.commit()

    if active is None:
        # 平台还没下发定价策略：拒绝，而不是当成「免费」或「0 点」
        raise PolicyNotConfiguredError(
            message="积分定价策略尚未配置，暂不受理该动作的报价",
            reason=ReasonCode.POLICY_MISSING,
        )

    body_json: dict[str, Any] = active.get("policy_body") or {}
    actions: dict[str, Any] = body_json.get("actions") or {}
    entry = actions.get(body.action)
    if not isinstance(entry, dict):
        # 该 action 没定价：不许套用别的动作的价格，更不许猜 0
        raise PolicyNotConfiguredError(
            message=f"动作 {body.action} 未配置定价，暂不受理报价",
            reason=ReasonCode.POLICY_MISSING,
        )

    # mode 是价格维度（草稿/精修常不同价）。策略声明了 modes 就必须命中，
    # 否则「戴 draft 的帽子按 base 价成交」会算错钱。
    modes = entry.get("modes")
    if body.mode and isinstance(modes, dict):
        entry = modes.get(body.mode)
        if not isinstance(entry, dict):
            raise PolicyNotConfiguredError(
                message=f"动作 {body.action} 的 {body.mode} 模式未配置定价",
                reason=ReasonCode.POLICY_MISSING,
            )

    raw_cost = entry.get("cost_points")
    if not isinstance(raw_cost, int) or isinstance(raw_cost, bool) or raw_cost < 0:
        # 策略体写坏了：宁可不可用，也不能把一个非整数/负数当价格用
        raise PolicyNotConfiguredError(
            message="定价策略中的 cost_points 不合法（需为非负整数）",
            reason=ReasonCode.POLICY_MISSING,
        )
    cost_points = int(raw_cost)

    ttl = _ttl_seconds(body_json.get("quote_ttl_seconds"))
    expires_at = datetime.now(UTC) + timedelta(seconds=ttl)
    quote_id = "quo_" + secrets.token_hex(12)
    pricing_policy_id = str(active["policy_id"])

    signature = _sign_quote(
        request,
        {
            "quote_id": quote_id,
            "action": body.action,
            "mode": body.mode,
            "cost_points": cost_points,
            "pricing_policy_id": pricing_policy_id,
            "policy_version_no": int(active.get("version_no") or 0),
            "input_hash": body.input_hash,
            "model_version_id": body.model_version_id,
            # **签名绑定 actor + 当前范围**：换账号、换租户/工作空间即失效
            "actor_id": scope.account_id,
            "tenant_id": scope.tenant_id,
            "workspace_id": scope.workspace_id,
            "exp": int(expires_at.timestamp()),
        },
    )

    return QuoteView(
        quote_id=quote_id,
        action=body.action,
        cost_points=cost_points,
        pricing_policy_id=pricing_policy_id,
        input_hash=body.input_hash,
        model_version_id=body.model_version_id,
        expires_at=expires_at,
        signature=signature,
    )


# ---------------------------------------------------------------------------
# 辅助
# ---------------------------------------------------------------------------


def _ttl_seconds(raw: Any) -> int:
    """策略给的 ``quote_ttl_seconds``，钳在 [60, 900]，非法值回落默认 300。"""
    if isinstance(raw, int) and not isinstance(raw, bool):
        return max(QUOTE_TTL_MIN, min(QUOTE_TTL_MAX, int(raw)))
    return QUOTE_TTL_DEFAULT


def _sign_quote(request: Request, claims: dict[str, Any]) -> str:
    """对报价声明做 HMAC-SHA256（hex）。

    ## 密钥从哪来

    项目没有「令牌签名密钥」配置项（同 asset 预览令牌的处境），
    所以用**只读挂载的 DB 口令 + release_id** 派生：两者都不进 Git，
    换部署即换密钥，旧报价自然失效。

    签名是**摘要不是凭据**：只证明「这份报价由本服务的这个 actor/scope 签发」，
    不含供应商成本、不含密钥。
    """
    settings = getattr(getattr(request.app.state, "sr", None), "settings", None)
    if settings is None:
        raise DependencyUnavailableError(
            message="运行时配置未就绪，无法签发报价",
            reason=ReasonCode.DEPENDENCY_TIMEOUT,
        )
    material = "\x1f".join(
        [
            _SIGN_PURPOSE,
            settings.db_password.get_secret_value(),
            str(settings.release_id),
        ]
    )
    key = hashlib.sha256(material.encode("utf-8")).digest()
    payload = json.dumps(
        claims, sort_keys=True, separators=(",", ":"), ensure_ascii=False
    )
    return hmac.new(key, payload.encode("utf-8"), hashlib.sha256).hexdigest()
