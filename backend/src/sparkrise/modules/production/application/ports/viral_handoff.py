"""production → 其它模块的交接 typed port（viral 版本 → 生产任务）。

依据 `03` §4：

> | production | ``create_generation`` / ``accept_viral_handoff`` /
> ``query_command_result`` | 本域任务/run/输入hash与handoff去重 |

`03` §4 只给了命令名，**没有给签名**（同 ``PointsPort`` 的处境）。
下面这份签名由 `31` 的两条要求推导：

- 「``create_generation/accept_viral_handoff``：确认脚本或 viral 版本 hash、
  参数/有效报价/用户确认、handoff stable command；**重复只一个本域 run**，
  无 quote 不外呼」→ 方法必须收：版本 hash、quote、``confirmed``、
  稳定命令键；返回里必须给出**本域 run**（否则调用方的 ``status_url``
  没有可指的对象）。
- `AGENTS.md`：跨模块不共享 Session → 与 ``PointsPort`` 一样，
  **不收 ``AsyncSession``**，由 adapter 自己开 UoW。

## 为什么 DTO 带 ``task_id`` 与 ``run_id`` 两个 ID

``viral_viral_video`` 有两列：``task_id``（生产任务业务标识）与
``production_run_ref``（生产域 run）。少给一个调用方就得自己猜，
而「猜不到就填 None」正是 VR-05 死链的成因（``task_id=null`` +
用 ``vv_id`` 冒充 run）。所以 port 直接把两个都交回去。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Protocol, runtime_checkable

from sparkrise.common.contracts.errors import ReasonCode, ValidationError


@dataclass(frozen=True)
class HandoffQuote:
    """交接用的报价（**由 production 校验**，viral 只透传字典）。

    `VR-05` 的请求体里 ``quote`` 是自由 dict（"由 production 域校验"），
    所以校验与解析都在 production 侧做——viral 不定义价格字段，
    也就不可能自己编一个价格。
    """

    pricing_policy_id: str
    quoted_points: int


@dataclass(frozen=True)
class HandoffTaskView:
    """一次 viral 交接产生的本域任务（安全 DTO）。"""

    task_id: str
    run_id: str
    status: str
    content_id: str
    cost_points: int
    points_reservation_id: str | None
    created: bool


def parse_handoff_quote(raw: Any) -> HandoffQuote:
    """把 ``VR-05`` 的 ``quote`` 字典解析成报价；**不合法直接拒**。

    「缺价不外呼」（`03` §4）：解析失败绝不回落到「按 0 点跑」。
    """
    if not isinstance(raw, dict):
        raise ValidationError(
            message="quote 必须是对象", reason=ReasonCode.VALIDATION_FAILED
        )
    policy_id = raw.get("pricing_policy_id")
    if not isinstance(policy_id, str) or not policy_id.strip():
        raise ValidationError(
            message="quote.pricing_policy_id 必填",
            reason=ReasonCode.POLICY_MISSING,
        )
    points = raw.get("quoted_points")
    if points == 0 and _handoff_points_disabled():
        # 点数功能关闭（默认）：AC-12 报价固定 0 点，0 点是合法的「未收费」报价
        return HandoffQuote(pricing_policy_id=policy_id.strip(), quoted_points=0)
    if not isinstance(points, int) or isinstance(points, bool) or points <= 0:
        raise ValidationError(
            message="quote.quoted_points 必须是正整数",
            reason=ReasonCode.VALIDATION_FAILED,
        )
    return HandoffQuote(pricing_policy_id=policy_id.strip(), quoted_points=int(points))


def _handoff_points_disabled() -> bool:
    """点数功能是否关闭（``SPARKRISE_POINTS_ENABLED=false``）。"""
    from sparkrise.modules.account.infrastructure.adapters.points_port import (
        points_enabled,
    )

    return not points_enabled()


@runtime_checkable
class ViralHandoffPort(Protocol):
    """把「已确认的 viral 版本」接成 production 的生成任务。"""

    async def accept_viral_handoff(
        self,
        *,
        tenant_id: str,
        workspace_id: str,
        library_id: str,
        business_node_id: str,
        viral_id: str,
        version_id: str,
        version_hash: str,
        source_revision: int,
        quote: HandoffQuote,
        command_id: str,
        confirmed: bool,
    ) -> HandoffTaskView:
        """建 run + 任务（**同一 handoff 命令只建一个**），返回两个真实 ID。"""
        ...
