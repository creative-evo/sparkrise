"""异步受理的统一引用片段（`03` §11）。

`03` §11 原文：「成功200/201，**异步接受202并返回
`{owner_service,run_id,status_url,events_url}`**」。

## 为什么 URL 由后端在 202 里给，而不是前端拼

前端若自己拼 ``/api/v1/{owner}/runs/{run_id}``，后端一调整路由
（改名、迁到 ``/api/stream``、加版本前缀），前端会**静默失效**：
用户看到的是「一直在加载」，而不是一个明确的 404。地址是服务端
的知识，就该由服务端给。

## 两个构造函数

- :func:`run_refs` —— 4 个键，给**没有** ``run_id`` 的响应模型用
- :func:`run_links` —— 3 个键，给**已有** ``run_id`` 的模型用

分两个只因为 Python 不允许同一个 ``**`` 里出现重复键；
它们生成的是同一套地址，不要各自演化。
"""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field, field_validator
from sparkrise.common.contracts.revision import RevisionInt

#: 异步受理的终态（`03` §11：「未完成不能使用"已保存/已生成/已退款"」）。
#:
#: 前半是 ``common/workflow.py`` 的 run 终态；后半是「资源型」受理
#: （退款单 / 爆款改写 / 会话清理）自己的终态——它们没有 workflow_run，
#: 但语义同样是「到这里就不会再变了」。
TERMINAL_STATUSES: frozenset[str] = frozenset(
    {
        "succeeded",
        "failed",
        "cancelled",
        "dead",
        "refunded",
        "adapted",
        "purged",
    }
)


class RunRefs(BaseModel):
    """异步受理的引用四件套。

    **为什么四个字段一起出现**：只给 ``run_id`` 不够——调用方拿到 id
    之后仍然要猜地址；只给 ``status_url`` 又拿不到稳定标识做日志关联。
    """

    model_config = ConfigDict(extra="forbid")

    #: 产生本次 run 的服务（`plan`/`production`/`viral`/`conversation`/`account`）
    owner_service: str
    run_id: str
    #: 轮询状态：``GET`` 返回 :class:`RunSnapshot`
    status_url: str
    #: SSE 事件流：``GET`` 返回 ``text/event-stream``
    events_url: str


class RunSnapshot(BaseModel):
    """run 快照（``status_url`` 的响应体）。

    `03` §3 要求它回 ``status`` / ``revision`` / ``last_event_seq`` /
    真实阶段 / 结果与错误。**结果与费用摘要不在本层拼**——那要按域读
    业务表，属于各自读接口；观测层只回答「跑到哪了、成没成」，
    否则这里会长成第二个业务投影，两边迟早不一致。
    """

    model_config = ConfigDict(extra="forbid")

    owner_service: str
    run_id: str
    status: str
    #: 业务 run 类型，如 ``plan.generate``；资源型受理为受理对象类型
    run_type: str | None = None
    #: 当前阶段（run 型取最近一个已执行步骤的 ``step_key``）
    stage: str | None = None
    #: 0-100，按已消耗步骤/上限估算。**不是时间估算**，不做假精确
    progress: int = Field(default=0, ge=0, le=100)
    #: 事件水位：``events_url`` 从 ``seq > last_event_seq`` 继续即无重复
    last_event_seq: str = "0"

    @field_validator("last_event_seq", mode="before")
    @classmethod
    def sequence(cls, value):
        import re
        result = str(value)
        if not re.fullmatch(r"0|[1-9][0-9]{0,19}", result) or int(result) > 2**64 - 1:
            raise ValueError("invalid sequence")
        return result
    #: 行修订号（`03` §3 的 ``revision``）。**不是业务版本号**
    revision: RevisionInt = 0
    error_code: str | None = None
    #: 到了终态，``events_url`` 会在发完最后一帧后关流
    terminal: bool
    created_at: datetime | None = None
    updated_at: datetime | None = None


def run_links(owner_service: str, run_id: str) -> dict[str, str]:
    """只含 3 个字段（``owner_service`` / ``status_url`` / ``events_url``）。"""
    base = f"/api/v1/{owner_service}/runs/{run_id}"
    return {
        "owner_service": owner_service,
        "status_url": base,
        "events_url": f"{base}/events",
    }


def run_refs(owner_service: str, run_id: str) -> dict[str, str]:
    """4 个字段全给（含 ``run_id``），供 ``**run_refs(...)`` 展开。"""
    return {"run_id": run_id, **run_links(owner_service, run_id)}


def is_terminal(status: str) -> bool:
    return status in TERMINAL_STATUSES
