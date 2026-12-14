"""ai → 其它模块的只读模型目录 typed port（`AS-21` 交集的一半）。

## 为什么需要这个 port

`03:71` 的 `AS-21` 原文：

> `GET /model-options` | stage/当前范围 | **AI 目录能力与 asset 选用权限交集**，
> 只返回可公开字段

交集的两半分别住在两个模块：目录在 ``ai_model_version``（AI 域），
选用权限在 ``asset_model_access_policy``（asset 域）。`AGENTS.md` 硬边界
禁止跨模块 SQL JOIN/FK/共享 Session，所以 asset 侧**不能**自己读
``ai_model_version`` 补齐 ``display_name``——那既越界，也必然只能拿
``model_version_id`` 冒充显示名（假数据）。

于是由 AI 域（数据 owner）发布这个只读 port，asset 侧只认 Protocol，
装配在 ``app/ports.py``。

## 只返回可公开字段（契约原文）

``ai_model_version`` 里有 22 列，其中 ``pricing`` / ``currency`` /
``region_policy`` / ``provider_account_ref`` / ``adapter_config`` **一律不出这个
port**：

- ``provider_account_ref`` 指向供应商账号（凭据归属），客户侧不需要、也不该看到；
- ``pricing`` 是平台成本口径，客户看到的是点数报价（`AC-12`），两套价格混在
  一起必然有一天被当成同一件事；
- ``adapter_*`` 是内部实现细节（换适配器不该是客户可见变更）。

DTO 只有三列：``model_version_id``（稳定标识）、``display_name``（用户可见名）、
``status``（受控状态，用于判断「目录里还算不算可用」）。

## 为什么端口签名里**没有 stage**

``ai_model_version`` 的真实 DDL（`db/ddl-DB-03.sql:159`）**没有 stage 列**——
「阶段」不是 AI 域的概念，它是 asset 侧准入策略的属性
（``asset_model_access_policy.stage``，见 `AS-22`）。

所以交集按 **``model_version_id``** 求，``stage`` 由 asset 侧用它自己的策略过滤。
若把 stage 硬塞进这个 port，AI 域就得去猜「production 到底对应目录里的什么」，
而那个映射在 AI 域根本不存在——只能编。

## 目录可见性：平台目录 + 本租户目录

``ai_model_version`` 用 ``scope_key`` 区分目录作用域（`26` §48）：

| `catalog_scope` | `owner_tenant_id` | `scope_key` |
| --- | --- | --- |
| ``global`` | NULL | ``platform`` |
| ``tenant`` | 非空 | ``tenant:<id>`` |

一个租户能用的目录 = ``platform`` + ``tenant:<自己>``。**不含任何别的租户的
私有目录**——那既是越权，也会把别家的私有模型名泄露出去。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol, runtime_checkable


@dataclass(frozen=True)
class PublicModelView:
    """目录里一个**可公开**的模型版本（`AS-21` 的候选集元素）。

    只含三列，理由见模块 docstring「只返回可公开字段」。
    """

    model_version_id: str
    display_name: str
    status: str


@runtime_checkable
class AiModelCatalogPort(Protocol):
    """AI 域发布的**只读**目录端口。

    只读是刻意的：`AS-22` 原文「不能改 AI 目录能力/凭据」，
    所以调用方拿到的对象没有写方法，连「顺手改个 display_name」都做不到。
    """

    async def list_public_models(self, *, tenant_id: str) -> list[PublicModelView]:
        """列出该租户**可见且可用**的模型版本。

        「可用」= ``status = 'active'``：``draft`` 还没上架、``retired`` 已退役、
        ``disabled`` 被停用，三者都不该出现在客户的可选列表里
        （``MODEL_STATUS``，见 ai 模块仓储）。

        **目录为空不是错误**：新部署的库本来就可能一条模型都没有。
        返回 ``[]``，由调用方决定怎么呈现——不要为此抛 503，
        否则「还没配目录」会被前端当成「服务挂了」。
        """
        ...
