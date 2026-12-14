"""通用供应商客户端（**不含业务解析**）。

本包只放「怎么和外部供应商把话说对」的那一层：HTTP 形状、鉴权头、
超时/重试/错误映射。**响应到契约模型的映射属于各 owner 模块的适配器**
（``modules/*/infrastructure/adapters/``），不在这里——否则
``common/`` 会长出一个「所有业务共用的大 if」。

见 :mod:`sparkrise.common.providers.openai_compatible`。
"""

from __future__ import annotations

__all__: list[str] = []
