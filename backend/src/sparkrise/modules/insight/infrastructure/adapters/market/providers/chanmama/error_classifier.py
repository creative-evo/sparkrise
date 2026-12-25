"""供应商响应/错误分类（W0 §1 的 E50000 规则）。

## 为什么不能把 ``code=50000`` 一律当「无结果」

材料 §8 通用说明说 50000 = 查询无结果/无匹配数据；但 #85 的 50000 是
「系统错误」、#86 是「处理最后结果超时」。直接当空列表会把超时/系统错误
缓存成"确认没有"——之后用户看到的「无结果」是假的，且可能掩盖计费。

所以分类器默认**保守**：

| 分类 | 判定 | 处理 |
| --- | --- | --- |
| ``ok`` | ``code==0`` 且业务体非空 | 进映射 |
| ``no_result_confirmed`` | ``code==50000`` **且** 命中登记白名单 ``(api, msg 模板, data 形状)`` | 可记"确无结果"，不写空缓存给后续复用 |
| ``param_error`` | ``code==-1`` 或 msg 含参数/日期/格式类词 | 拒绝，不重试 |
| ``permission`` | ``code==52000`` / HTTP 401/403 / msg 含权限/会员/鉴权/key | 拒绝，停用 |
| ``timeout`` | 客户端超时 或 msg 含超时 | 未知，停发核对 |
| ``rate_limit`` | HTTP 429 或 msg 含频繁/限流/风控 | 退避/拒绝 |
| ``credits_exhausted`` | msg 含积分/余额 | 拒绝 |
| ``malformed`` | 坏 JSON/缺信封/超大 | 拒绝 |
| ``unknown`` | 其它一切（含未登记的白名单外 50000） | **未知**：不写空缓存、不重试、不续发 |

白名单初始为空：所有 50000 都是 ``unknown``，直到供应商确认或经批准
小额实测后按端点登记。
"""

from __future__ import annotations

from typing import Final

#: 分类枚举（落库 `insight_market_call.classification`）
CLASSIFICATIONS: Final[tuple[str, ...]] = (
    "ok",
    "no_result_confirmed",
    "param_error",
    "permission",
    "timeout",
    "rate_limit",
    "credits_exhausted",
    "malformed",
    "unknown",
)

#: 是否属于「发送后结果未知」（费用不确定，必须保留预占并核对）
UNKNOWN_OUTCOMES: Final[frozenset[str]] = frozenset({"unknown", "timeout"})

#: 可判定为"确定失败且上游明确未计费/未受理"的分类（可释放预占）
DEFINITE_FAILURE_OUTCOMES: Final[frozenset[str]] = frozenset(
    {"param_error", "permission", "malformed", "rate_limit", "credits_exhausted"}
)

#: 无结果白名单：``(api, msg 关键词, 业务体形状)``。
#: 初始为空——未登记前所有 50000 一律 ``unknown``。登记须经供应商确认
#: 或批准的小额实测（W0 未决项 3），**不要**为了让测试通过提前填。
NO_RESULT_WHITELIST: Final[tuple[tuple[str, str, str], ...]] = ()

#: 参数类关键词（msg 命中 → ``param_error``）
_PARAM_HINTS = ("参数", "日期", "格式", "必填", "非法", "param", "invalid")
#: 权限类关键词
_PERMISSION_HINTS = ("权限", "会员", "鉴权", "认证", "无权限", "unauthorized", "forbidden", "api key", "key")
#: 超时类关键词
_TIMEOUT_HINTS = ("超时", "timeout")
#: 限流类关键词
_RATE_HINTS = ("频繁", "限流", "风控", "rate limit", "too many")
#: 积分/余额类关键词
_CREDIT_HINTS = ("积分", "余额", "额度不足", "credit", "balance")


def _contains_any(text: str, hints: tuple[str, ...]) -> bool:
    low = text.lower()
    return any(h in low for h in hints)


def classify_response(
    *,
    api: str,
    envelope_code: int | None,
    msg: str,
    business_shape: str | None = None,
    http_status: int | None = None,
    timed_out: bool = False,
    malformed: bool = False,
) -> str:
    """把一个响应（或失败）归入 :data:`CLASSIFICATIONS` 之一。

    ``business_shape``：``"list"`` / ``"dict"`` / ``None``（无业务体）。
    ``envelope_code`` 为 ``None`` 表示响应没有可用信封（坏 JSON/缺 code）。
    """
    if timed_out:
        return "timeout"
    if malformed or envelope_code is None:
        return "malformed"
    if http_status == 429:
        return "rate_limit"
    if http_status in (401, 403):
        return "permission"

    text = msg or ""
    if envelope_code == 0:
        return "ok"

    if envelope_code == 50000:
        for wl_api, wl_msg, wl_shape in NO_RESULT_WHITELIST:
            if wl_api == api and wl_msg in text and (wl_shape == (business_shape or "")):
                return "no_result_confirmed"
        return "unknown"

    if envelope_code == 52000:
        return "permission"
    if envelope_code == -1:
        if _contains_any(text, _PERMISSION_HINTS):
            return "permission"
        return "param_error"

    if _contains_any(text, _PERMISSION_HINTS):
        return "permission"
    if _contains_any(text, _TIMEOUT_HINTS):
        return "unknown"
    if _contains_any(text, _RATE_HINTS):
        return "rate_limit"
    if _contains_any(text, _CREDIT_HINTS):
        return "credits_exhausted"
    if _contains_any(text, _PARAM_HINTS):
        return "param_error"
    return "unknown"


__all__ = [
    "CLASSIFICATIONS",
    "DEFINITE_FAILURE_OUTCOMES",
    "NO_RESULT_WHITELIST",
    "UNKNOWN_OUTCOMES",
    "classify_response",
]
