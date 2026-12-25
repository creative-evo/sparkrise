"""D-2：CH-01 建会话的业务节点复核端口与 conversation 路由接入守卫。"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from sparkrise.modules.asset.application.ports.business_node_lookup import (
    BusinessNodeLookupPort,
)


class TestBusinessNodeLookupPort:
    def test_adapter_satisfies_protocol(self) -> None:
        from sparkrise.modules.asset.infrastructure.adapters.business_node_lookup import (
            AssetBusinessNodeLookupAdapter,
        )

        adapter = AssetBusinessNodeLookupAdapter(engine=object())
        assert isinstance(adapter, BusinessNodeLookupPort)

    async def test_node_exists_sql_has_tenant_library_softdelete(self) -> None:
        """查询必须带 tenant + library + deleted_at IS NULL，防跨库/软删节点被认。"""
        import inspect

        from sparkrise.modules.asset.infrastructure.adapters.business_node_lookup import (
            AssetBusinessNodeLookupAdapter,
        )

        src = inspect.getsource(AssetBusinessNodeLookupAdapter.node_exists)
        assert "asset_business_node" in src
        assert "tenant_id = :t" in src
        assert "library_id = :lib" in src
        assert "deleted_at IS NULL" in src


class TestConversationUsesPort:
    def test_conversation_route_has_no_asset_table_sql(self) -> None:
        """conversation 路由文件不得直接出现 asset_business_node 表 SQL（架构边界）。"""
        from pathlib import Path

        src = Path(
            "src/sparkrise/modules/conversation/api/routes/conversation.py"
        ).read_text(encoding="utf-8")
        import re

        # 只查 SQL 字符串里的表名（注释里提到的表名不算；架构测试也按 SQL 字面量判）
        sql_tables = re.findall(r"(?:FROM|INTO|UPDATE|JOIN)\s+(asset_[a-z_]+)", src)
        assert "asset_business_node" not in sql_tables

    def test_create_conversation_uses_node_lookup_port(self) -> None:
        import inspect

        from sparkrise.modules.conversation.api.routes import conversation

        src = inspect.getsource(conversation.create_conversation)
        assert "business_node_lookup" in src or "_node_in_library" in src
