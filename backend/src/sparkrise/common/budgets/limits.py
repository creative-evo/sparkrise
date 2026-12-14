"""查询预算与费用预算（防单请求拖垮系统 / 防费用失控）。

依据：
- `31` §327/§335：port 携带「预算」，AI 持久 call 需「预算/lease」
- `31` §408：「预算/拒超长在 hash 前完成」——**先判预算，再算 hash**
- `24` §3：``TrustedExecutionContext`` 携带「deadline/预算」
- `AGENTS.md`：「预算/审批/幂等/查单/审计与 kill switch 控制」

## 两类预算

| 类型 | 用途 | 超限行为 |
| --- | --- | --- |
| **QueryBudget** | 单次查询/扫描的行数、时间、深度上限 | 截断并标记 `partial`，**不静默返回全部** |
| **CostBudget** | AI/平台调用的 token/次数/金额 | **拒绝**，返回 `E0011 POLICY_NOT_CONFIGURED` 或专门错误 |

## 为什么必须有预算

没有预算时，一个 `SELECT * FROM asset_item WHERE ...` 就能把 2GB MySQL 拖死；
一个循环调用 AI 的 bug 就能烧掉整月配额。预算是**最后一道闸门**，
比在业务代码里到处写 ``LIMIT`` 可靠。

## 为什么「拒超长在 hash 前完成」

如果把 10MB 的 payload 先做 sha256 再判断超限，攻击者可以反复发送大包
消耗 CPU。所以：**先比大小，再算 hash**。
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from enum import StrEnum

from sparkrise.common.contracts.errors import (
    PolicyNotConfiguredError,
    RateLimitedError,
    ReasonCode,
    ValidationError,
)

#: 单次查询默认上限（保守初值，S7 按真实主机压测调整）
DEFAULT_MAX_ROWS = 200
DEFAULT_MAX_DEPTH = 3
DEFAULT_MAX_MILLIS = 3000

#: 请求体大小上限（`31` §17：413 用于 body 超限）
MAX_REQUEST_BYTES = 1024 * 1024  # 1 MiB


class BudgetKind(StrEnum):
    """预算类型。"""

    QUERY = "query"
    COST = "cost"


@dataclass
class QueryBudget:
    """单次查询的预算。

    **用法**：``execution_context.budget`` 携带，仓储层每次查询前检查。
    """

    max_rows: int = DEFAULT_MAX_ROWS
    max_depth: int = DEFAULT_MAX_DEPTH
    max_millis: int = DEFAULT_MAX_MILLIS

    _consumed_rows: int = field(default=0, init=False, repr=False)
    _started_at: float = field(default=0.0, init=False, repr=False)

    def start(self) -> None:
        self._started_at = time.monotonic()

    def try_consume(self, rows: int) -> bool:
        """记录消耗，返回是否仍在预算内。

        返回 ``False`` 时调用方应**停止继续查**并把结果标记为 ``partial``。
        """
        self._consumed_rows += rows
        return self._consumed_rows <= self.max_rows

    def check_time(self) -> None:
        """检查时间预算，超时抛 ``RateLimitedError``（保护系统而非惩罚用户）。"""
        if self._started_at <= 0:
            return
        elapsed_ms = (time.monotonic() - self._started_at) * 1000
        if elapsed_ms > self.max_millis:
            raise RateLimitedError(
                message=f"查询超过 {self.max_millis}ms 预算，已中止",
                reason=ReasonCode.RATE_LIMIT_EXCEEDED,
            )

    @property
    def consumed_rows(self) -> int:
        return self._consumed_rows

    @property
    def exhausted(self) -> bool:
        return self._consumed_rows >= self.max_rows


@dataclass
class CostBudget:
    """AI / 平台调用的费用预算。

    单位是**「点」**（内部计价单位），不是货币——货币换算在 account 模块。
    """

    max_calls: int = 1
    max_tokens: int = 8000
    max_points: int = 100

    calls_used: int = 0
    tokens_used: int = 0
    points_used: int = 0

    def reserve_call(self, *, tokens: int, points: int) -> None:
        """**调用前**预约。超限直接拒，不等到账单出来。

        `31` §335 原文：「ai 持久 call / logicalkey + 预约 + Outbox 后 ≤5 秒返回 accept」。
        """
        if self.calls_used + 1 > self.max_calls:
            raise PolicyNotConfiguredError(
                message=f"超出调用次数预算（{self.max_calls}）",
                reason=ReasonCode.POLICY_MISSING,
            )
        if self.tokens_used + tokens > self.max_tokens:
            raise PolicyNotConfiguredError(
                message=f"超出 token 预算（{self.max_tokens}）",
                reason=ReasonCode.POLICY_MISSING,
            )
        if self.points_used + points > self.max_points:
            raise PolicyNotConfiguredError(
                message=f"超出点数预算（{self.max_points}）",
                reason=ReasonCode.POLICY_MISSING,
            )
        self.calls_used += 1
        self.tokens_used += tokens
        self.points_used += points

    def refund(self, *, tokens: int, points: int) -> None:
        """调用失败时退还（**只退额度，不退已产生的实际成本**）。"""
        self.calls_used = max(0, self.calls_used - 1)
        self.tokens_used = max(0, self.tokens_used - tokens)
        self.points_used = max(0, self.points_used - points)

    @property
    def exhausted(self) -> bool:
        return self.calls_used >= self.max_calls


def check_payload_size(size_bytes: int, *, limit: int = MAX_REQUEST_BYTES) -> None:
    """**在算 hash 之前**检查请求体大小（`31` §408）。

    超限返回 413（`31` §17：413 用于 body/媒体容量超限）。
    """
    if size_bytes > limit:
        raise ValidationError(
            message=f"请求体 {size_bytes} 字节超过 {limit} 上限",
            reason=ReasonCode.VALIDATION_FAILED,
            http_status=413,
        )


def check_text_length(text: str, *, limit: int) -> None:
    """检查文本长度（**在算 hash 前**）。

    `31` §408 原文：「预算/拒超长在 hash 前完成」——避免大字符串摘要消耗 CPU。
    """
    if len(text) > limit:
        raise ValidationError(
            message=f"文本长度 {len(text)} 超过 {limit} 上限",
            reason=ReasonCode.VALIDATION_FAILED,
            http_status=413,
        )
