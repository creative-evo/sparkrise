"""``AiModelCatalogPort`` 的本地适配器（AI 侧唯一实现）。

`AS-21` 的交集里「目录」那一半从这里出。

## 只读、只三列

SQL 只 ``SELECT model_version_id, display_name, status``。**不 ``SELECT *``**：
`ai_model_version` 有 ``pricing`` / ``region_policy`` / ``provider_account_ref``
这类不该给客户看的列，``SELECT *`` 之后只要有人在 DTO 里多加一个字段透传，
凭据归属与成本口径就漏出去了。列名写死，漏不了。

## 为什么读 ``status = 'active'``

``MODEL_STATUS = {"draft", "active", "retired", "disabled"}``（见本模块仓储）。
``draft`` 还没上架、``retired`` 已退役、``disabled`` 被停用——客户选了它们，
要到真正发起调用时才在 AI 侧失败，比「一开始就不显示」糟糕得多。

## 为什么不抛「目录未配置」

空目录是合法状态（新部署、还没导入模型）。这里返回 ``[]``，
由 asset 侧与准入策略求交后给前端一个空集合——**不是 503**。
503 的语义是「依赖不可用」，而 DDL 与连接都正常时「没有行」不是不可用。
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from sqlalchemy import text

from sparkrise.common.db import session_scope
from sparkrise.modules.ai.application.ports.model_catalog import PublicModelView
from sparkrise.modules.ai.infrastructure.persistence.repositories import (
    PLATFORM_SCOPE_KEY,
    tenant_scope_key,
)

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncEngine


#: 单次最多返回多少个目录条目。
#:
#: 这个接口没有游标（`AS-21` 的响应是固定对象，不是 ``Page``），所以必须有个
#: 上界，避免某天目录被灌进十万行时把整个响应撑爆。1000 个模型远超任何
#: 真实客户的可选项规模；真到那个量级，应当先改契约加游标，而不是静默截断
#: 一批用户看不见的模型——所以这里**不截断**，超界直接报错让人发现。
MAX_CATALOG_ROWS = 1000


class AiModelCatalogAdapter:
    """用 ``ai_model_version`` 实现 ``AiModelCatalogPort``。"""

    def __init__(self, engine: AsyncEngine) -> None:
        self._engine = engine

    async def list_public_models(self, *, tenant_id: str) -> list[PublicModelView]:
        """平台目录 + 本租户私有目录里的 ``active`` 模型版本。"""
        scopes = [PLATFORM_SCOPE_KEY]
        tid = (tenant_id or "").strip()
        if tid:
            scopes.append(tenant_scope_key(tid))

        params: dict[str, str] = {}
        placeholders: list[str] = []
        for i, key in enumerate(scopes):
            name = f"s{i}"
            placeholders.append(f":{name}")
            params[name] = key

        async with session_scope(self._engine) as db:
            rows = (
                await db.execute(
                    text(
                        f"""
                        SELECT model_version_id, display_name, status
                          FROM ai_model_version
                         WHERE status = 'active'
                           AND scope_key IN ({", ".join(placeholders)})
                         ORDER BY display_name ASC, model_version_id ASC
                         LIMIT :lim
                        """
                    ),
                    {**params, "lim": MAX_CATALOG_ROWS + 1},
                )
            ).mappings().all()

        if len(rows) > MAX_CATALOG_ROWS:
            raise ValueError(
                f"模型目录条目 {len(rows)} 超过单次上限 {MAX_CATALOG_ROWS}；"
                f"AS-21 响应是固定对象没有游标，需要先改契约再放量"
            )

        return [
            PublicModelView(
                model_version_id=str(r["model_version_id"]),
                display_name=str(r["display_name"]),
                status=str(r["status"]),
            )
            for r in rows
        ]
