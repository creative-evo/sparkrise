"""worker 侧「外部能力」端口注册表。

## 为什么需要这一层

13 个 Celery 队列里，有一部分**必须有外部服务**才能完成：ASR 转写、
向量化、LLM 生成、媒体渲染、平台发布/取数。这些实现都不在本仓
（`modules/*/infrastructure/adapters/` 目前全是空的）。

两种错误做法：

| 做法 | 后果 |
| --- | --- |
| 任务直接返回 ``{"ok": True}`` | 库里状态不改、下游永远等不到结果，**假成功**最危险 |
| 任务里 ``if settings.xxx: ...else: pass`` | 少配一个环境变量就静默不干活，没人发现 |

所以：**外部实现通过能力名注册进来；没注册就显式失败**。

```
register_port(CAP_ASSET_TRANSCRIBE, my_asr)
     ↓
worker 执行 asset.parse → get_port(...) 命中 → 真的调
                        → 未命中 → PortNotConfiguredError（不写假数据）
```

## 与 `common/storage` 的分工

``storage`` 是**对象存储**这个具体端口；本文件是「按能力名查找任意外部实现」
的通用登记处。两者不重叠：storage 由配置构造，本表由部署方/测试显式注册。

## 为什么能力名是字符串常量而不是 Enum

能力名是**跨进程契约**（部署脚本、worker 启动参数、测试都要用）。
Enum 成员改名会让字符串契约静默失配（``str(Enum)`` 是 ``ClassName.MEMBER``），
常量字符串改名则是 ``grep`` 就能发现的全量替换。
"""

from __future__ import annotations

import inspect
from typing import Any

from sparkrise.common.contracts.errors import (
    DependencyUnavailableError,
    ReasonCode,
)

# ---- 能力名（跨进程契约，勿随意改名）----

#: 语音转写（素材解析第一阶段）
CAP_ASSET_TRANSCRIBE = "asset.transcribe"
#: 文本向量化（分块入库前）
CAP_ASSET_EMBED = "asset.embed"

#: 内容计划生成（LLM）
CAP_PLAN_GENERATE = "plan.generate"

#: 视频/图文生成（媒体模型）
CAP_PRODUCTION_GENERATE = "production.generate"
#: 合成渲染（剪辑器/ffmpeg 集群）
CAP_PRODUCTION_RENDER = "production.render"

#: 平台发布（抖音/小红书/视频号 …）
CAP_DISTRIBUTION_PUBLISH = "distribution.publish"

#: 平台指标拉取
CAP_INSIGHT_SYNC = "insight.sync"
#: 导入文件读取（把 object_key 读成行）
CAP_INSIGHT_IMPORT_READ = "insight.import.read"
#: 分析报告生成（LLM）
CAP_INSIGHT_REPORT = "insight.report"

#: 爆款结构拆解（LLM + 抓取）
CAP_VIRAL_ANALYZE = "viral.analyze"

#: 对话轮次推进（LLM 编排）
CAP_CONVERSATION_TURN = "conversation.turn"

#: 供应商模型调用（OpenAI 兼容 / 各家 SDK）
CAP_AI_PROVIDER = "ai.provider"

#: 市场数据（外部供应商，CHG-013）：按平台/能力路由到适配器；默认全关不注册
CAP_INSIGHT_MARKET = "insight.market"

#: 全部能力名（**唯一事实源**）。
#:
#: ## 为什么要有一个集中列表
#:
#: 启动自检要回答「缺了哪些」，就必须知道「一共有哪些」。如果自检处自己
#: 再手写一份列表，加一个新 `CAP_*` 时忘了同步，自检就会**漏报**——而漏报
#: 的恰恰是新增的那个能力，等于自检越用越不准。
#:
#: 所以这里集中列出，`app/lifespan.py` 的自检直接读它。**新增能力时只需
#: 改这一处**（连同上面的常量定义）。
#:
#: 注意：它是 `tuple` 而不是 `frozenset`——自检日志里按文档顺序输出更易读，
#: 顺序即上面定义的顺序（素材 → 计划 → 生产 → 分发 → 洞察 → 爆款 → 对话 → AI）。
CAPABILITIES: tuple[str, ...] = (
    CAP_ASSET_TRANSCRIBE,
    CAP_ASSET_EMBED,
    CAP_PLAN_GENERATE,
    CAP_PRODUCTION_GENERATE,
    CAP_PRODUCTION_RENDER,
    CAP_DISTRIBUTION_PUBLISH,
    CAP_INSIGHT_SYNC,
    CAP_INSIGHT_IMPORT_READ,
    CAP_INSIGHT_REPORT,
    CAP_VIRAL_ANALYZE,
    CAP_CONVERSATION_TURN,
    CAP_AI_PROVIDER,
    CAP_INSIGHT_MARKET,
)


class PortNotConfiguredError(DependencyUnavailableError):
    """外部能力未注册。

    ``DEPENDENCY_UNAVAILABLE``（E0007/503）而不是 ValueError：
    对调用方而言这就是「依赖暂时不可用」，不该按参数错误处理。
    ``reason=POLICY_MISSING`` 让运维一眼看出是**没配置**，不是网络抖动。
    """

    def __init__(self, capability: str, *, task_name: str) -> None:
        super().__init__(
            message=(
                f"外部依赖 {capability} 未配置：{task_name} 无法执行。"
                f"已拒绝伪造结果（请先注册该能力实现）"
            ),
            reason=ReasonCode.POLICY_MISSING,
        )
        self.capability = capability
        self.task_name = task_name


#: 能力名 → 实现（可以是任意可调用/对象，由调用方按约定使用）
_PORTS: dict[str, Any] = {}


def register_port(capability: str, impl: Any) -> None:
    """注册（或替换）一个外部能力实现。"""
    _PORTS[capability] = impl


def unregister_port(capability: str) -> None:
    _PORTS.pop(capability, None)


def get_port(capability: str) -> Any | None:
    """取实现；未注册返回 ``None``（调用方必须显式处理）。"""
    return _PORTS.get(capability)


def require_port(capability: str, *, task_name: str) -> Any:
    """取实现；未注册抛 :class:`PortNotConfiguredError`。"""
    impl = _PORTS.get(capability)
    if impl is None:
        raise PortNotConfiguredError(capability, task_name=task_name)
    return impl


def registered_capabilities() -> list[str]:
    """已注册的能力（供 ``/internal/metrics`` 与启动自检）。"""
    return sorted(_PORTS)


def reset_ports() -> None:
    """仅测试用：清空注册表。"""
    _PORTS.clear()


def payload_result(envelope: Any, key: str) -> Any | None:
    """从信封 payload 里取「调用方已算好的结果」。

    ## 为什么允许这条旁路

    任务重试、以及「上游已拿到结果、只想让 worker 落库」的场景（例如
    回调先到、worker 后跑）都需要它。它**不是** stub：结果由调用方给，
    worker 只做校验与落库，缺字段依旧报错。

    与端口的关系：payload 有结果就**不调端口**，两者都不存在才失败。
    """
    payload: dict[str, Any] = getattr(envelope, "payload", {}) or {}
    return payload.get(key)


async def await_result(value: Any) -> Any:
    """端口实现可以是同步函数，也可能是协程函数——统一在此 await。

    **不吞异常**：端口抛什么就往上抛什么，由任务层记 FAILED。
    """
    if inspect.isawaitable(value):
        return await value
    return value
