"""GAP-01 品牌异步同步到 BrandVault 的处理器测试（66 §1.2）。

覆盖：Inbox 去重、BV 未配置跳过、成功同步、回包 brand_id 不匹配不得视为已确认。
不跑真网络：BrandvaultClient 用替身，只断言「调了谁 / 参数对不对 / 返回什么」。
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import pytest

from sparkrise.modules.asset.application import brand_sync_task as task
from tests.unit._sqlite_session import SqliteDB

TENANT, WS, LIB = "t1", "w1", "lib1"
BRAND = "nod_brand"
NOW = datetime(2026, 12, 24, 9, 0, tzinfo=UTC)

TABLES = ("asset_bv_brand_binding", "asset_business_node", "asset_brand_profile", "asset_outbox_event", "asset_inbox_receipt")


def _fill(db: SqliteDB, table: str, **values: Any) -> None:
    """按 DDL 把 NOT NULL 且无默认值的列补上占位值（同 test_brandvault_integration）。"""
    for _cid, name, ctype, notnull, default, _pk in db.conn.execute(f'PRAGMA table_info("{table}")').fetchall():
        if name in values or not notnull or default is not None:
            continue
        if ctype in ("INTEGER", "NUMERIC"):
            values[name] = 0
        elif ctype == "BLOB":
            values[name] = b"\x00" * 32
        elif name in ("tags", "tone_tags", "brand_colors", "logo_rules", "auth_channels", "attributes"):
            values[name] = "[]"
        else:
            values[name] = "x"
    db.seed(table, **values)


def _db() -> SqliteDB:
    db = SqliteDB(TABLES)
    _fill(
        db, "asset_business_node",
        tenant_id=TENANT, workspace_id=WS, library_id=LIB, node_id=BRAND,
        parent_node_id=None, node_type_code="brand", display_name="拾光咖啡",
        status="active", deleted_at=None, created_at=NOW, updated_at=NOW,
    )
    _fill(
        db, "asset_brand_profile",
        tenant_id=TENANT, workspace_id=WS, library_id=LIB, brand_id=BRAND,
        revision=1, banned_words=json.dumps({"zh": ["最"], "en": ["best"]}),
        brand_colors=json.dumps(["#6C4CF6"]),
        tone_tags=json.dumps(["温暖"]), target_audience="白领", slogan="慢一点",
        deleted_at=None, created_at=NOW, updated_at=NOW,
    )
    return db


def _envelope(brand_id: str = BRAND, revision: int = 1) -> Any:
    return SimpleNamespace(
        scope=SimpleNamespace(tenant_id=TENANT, workspace_id=WS, library_id=LIB),
        payload={"tenant_id": TENANT, "brand_id": brand_id, "revision": revision, "library_id": LIB},
        task_id="a" * 32, run_id=f"brand:{brand_id}:{revision}",
    )


class _FakeClient:
    def __init__(self, reply: dict[str, Any]) -> None:
        self.reply = reply
        self.calls: list[dict[str, Any]] = []

    async def upsert_brand(self, brand: dict[str, Any]) -> dict[str, Any]:
        self.calls.append(brand)
        return {**brand, **self.reply}


class TestBrandSyncHandler:
    async def test_synced_when_bv_configured(self, monkeypatch: pytest.MonkeyPatch) -> None:
        db = _db()
        fake = _FakeClient({"brand_id": BRAND})
        monkeypatch.setattr("sparkrise.common.providers.brandvault.BrandvaultClient", lambda *a, **k: fake)
        monkeypatch.setattr(
            "sparkrise.common.config.settings.get_settings",
            lambda: SimpleNamespace(brandvault_base_url="http://bv:8080", brandvault_api_token="tok", brandvault_namespace_id="ns", brandvault_config_version_id="cfg"),
        )
        # brandvault_config_problem 用真实函数判定：配置齐 → None（启用）
        async with db.session_factory()() as session:
            await task.stage_brand_sync(session, tenant_id=TENANT, library_id=LIB, brand_id=BRAND)
            assert db.fetch("asset_bv_brand_binding", brand_id=BRAND)["status"] == "pending"
            out = await task.handle_brand_sync(session, _envelope())
            binding = db.fetch("asset_bv_brand_binding", brand_id=BRAND)
            assert binding["status"] == "synced" and binding["confirmed_revision"] == 1
        assert out["status"] == "synced"
        assert fake.calls and fake.calls[0]["brand_id"] == BRAND
        # 请求体包含核心字段
        body = fake.calls[0]
        assert body["name"] == "拾光咖啡" and body["slogan"] == "慢一点"
        assert sorted(body["banned_words"]) == ["best", "最"]

    async def test_unconfigured_bv_is_skipped(self, monkeypatch: pytest.MonkeyPatch) -> None:
        db = _db()
        monkeypatch.setattr(
            "sparkrise.common.config.settings.get_settings",
            lambda: SimpleNamespace(brandvault_base_url="", brandvault_api_token=""),
        )
        async with db.session_factory()() as session:
            out = await task.handle_brand_sync(session, _envelope())
        assert out["status"] == "skipped" and out["reason"] == "brandvault_unconfigured"

    async def test_duplicate_event_is_skipped_by_inbox(self, monkeypatch: pytest.MonkeyPatch) -> None:
        db = _db()
        fake = _FakeClient({"brand_id": BRAND})
        monkeypatch.setattr("sparkrise.common.providers.brandvault.BrandvaultClient", lambda *a, **k: fake)
        monkeypatch.setattr(
            "sparkrise.common.config.settings.get_settings",
            lambda: SimpleNamespace(brandvault_base_url="http://bv:8080", brandvault_api_token="tok", brandvault_namespace_id="ns", brandvault_config_version_id="cfg"),
        )
        async with db.session_factory()() as session:
            first = await task.handle_brand_sync(session, _envelope())
        async with db.session_factory()() as session:
            second = await task.handle_brand_sync(session, _envelope())
        assert first["status"] == "synced"
        assert second["status"] == "duplicate"
        assert len(fake.calls) == 1  # 第二次没再调 BV

    async def test_mismatched_brand_id_raises(self, monkeypatch: pytest.MonkeyPatch) -> None:
        db = _db()
        fake = _FakeClient({"brand_id": "other_brand"})
        monkeypatch.setattr("sparkrise.common.providers.brandvault.BrandvaultClient", lambda *a, **k: fake)
        monkeypatch.setattr(
            "sparkrise.common.config.settings.get_settings",
            lambda: SimpleNamespace(brandvault_base_url="http://bv:8080", brandvault_api_token="tok", brandvault_namespace_id="ns", brandvault_config_version_id="cfg"),
        )
        async with db.session_factory()() as session:
            with pytest.raises(ValueError):
                await task.handle_brand_sync(session, _envelope())

    async def test_missing_brand_id_skipped(self) -> None:
        db = _db()
        async with db.session_factory()() as session:
            out = await task.handle_brand_sync(session, _envelope(brand_id=""))
        assert out["status"] == "skipped" and out["reason"] == "missing_brand_id"
