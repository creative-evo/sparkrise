"""市场数据（外部供应商）的公开安全 DTO（`31` §3/§4 增量）。

本包只放**可公开投影**的类型：MarketContent / MarketMetrics /
MarketCapabilitiesView / MarketQueryView 等。跨模块 typed port 只传这里
的 DTO；原始供应商响应、鉴权串、私聊原文一律不进入。
"""
