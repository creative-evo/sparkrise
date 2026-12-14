"""worker 处理器的横切上下文（`HandlerContext`）。

## 为什么需要它

13 个队列的处理器签名原来只有 ``(session, envelope)``。生成任务**成功后要
把冻结的点数结算掉**（`03` §4 ``account.settle_points``）——那需要
``engine``（跨模块 port 自己开 UoW）和装配好的 ``ports``，两者都拿不到。

塞进 envelope 不行：envelope 是**跨进程消息**（`31` §448），
把 Engine/端口放进去既不可序列化，也等于让客户端消息决定服务端实现。
所以走第三条路：由 ``runtime.tasks._run_handler`` 在每个任务执行时构造一份
**进程内、不可变**的上下文对象传给处理器。

## 为什么放在 ``common/``

``runtime/`` 不能依赖业务模块（架构测试），业务模块也不该依赖 ``runtime``
（会形成 ``modules → runtime → modules`` 的环）。``common/`` 是两边都允许
依赖的最小公共层，且本文件**不含任何业务类型**（``engine``/``ports``
都是 ``Any``），符合「common 无业务真值」。

## 为什么字段允许 ``None``

- ``engine``：worker 没装 DB Engine 时（``bridge.set_engine_factory`` 未调用）
  只读/离线任务仍应能跑，不该因为「拿不到 engine」而整体失败。
- ``ports``：端口是否装配由启动方决定。**是否允许为 None 由处理器决定**：
  需要结算的处理器必须在有冻结时显式拒绝（见
  ``production.application.tasks._settle_points``），不能静默跳过。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class HandlerContext:
    """一次任务执行的横切依赖。**不可变**，不持有业务状态。"""

    #: worker 子进程长期 loop 上绑定的 Engine（装配失败为 None）
    engine: Any | None = None
    #: 跨模块 typed port 集合（``app/ports.py`` 的 ``Ports``；未装配为 None）
    ports: Any | None = None


__all__ = ["HandlerContext"]
