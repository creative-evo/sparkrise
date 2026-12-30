"""AS-41 版本许可写路径：自服务建许可（证据必填、商业许可经 B02 闸门）。

## 背景

`asset_asset_license` 仓储早已写好但没有任何 API 接线，导致真实用户上传的素材
在 B02 永远 ``blocked_license``。本端点补上这条写路径：

- 许可**版本化**（每提交一条新许可版本，不覆盖）；
- ``commercial=true`` 必须给 ``evidence_object_id``（31「用户声明不等于有效授权」
  的最小落地）；
- ``status`` 由服务端写 ``pending``，客户端不自报（``valid`` 需经审核端点）。

真 SQL（DDL 转 sqlite）+ 真仓储 + 路由函数直接调用（同 `test_as40_metadata_revision.py`）。
"""

from __future__ import annotations

import hashlib
import json
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any

import pytest
from starlette.datastructures import Headers
from starlette.requests import Request

from sparkrise.modules.asset.api.routes import assets as assets_route
from tests.unit._sqlite_session import SqliteDB

TENANT = "t-lic"
WS = "w-lic"
LIB = "lib-lic"
NODE = "nod-lic"
AID = "a1"
VER = "v1"
EVID = "obj_ev"
NOW = datetime(2026, 12, 30, 12, 0, tzinfo=UTC)

TABLES = (
    "asset_asset",
    "asset_asset_version",
    "asset_object_manifest",
    "asset_asset_license",
    "asset_idempotency_record",
)


def _make_engine(db: SqliteDB):
    factory = db.session_factory()

    @asynccontextmanager
    async def fake_scope(_engine: Any):
        cm = factory()
        async with cm as session:
            yield session

    return fake_scope


def _build_request() -> Request:
    async def receive() -> dict[str, Any]:
        return {"type": "http.request", "body": b"", "more_body": False}

    req = Request(
        {
            "type": "http",
            "method": "POST",
            "path": f"/api/v1/asset/assets/{AID}/versions/{VER}/licenses",
            "headers": Headers({}).raw,
            "query_string": b"",
            "state": {},
        },
        receive,
    )
    req.state.auth = SimpleNamespace(
        actor=SimpleNamespace(
            actor_id="u1",
            capabilities=frozenset({"asset_manage"}),
            scope=SimpleNamespace(
                tenant_id=TENANT, workspace_id=WS, library_id=LIB
            ),
        )
    )
    return req


@pytest.fixture()
def fake_db(monkeypatch: pytest.MonkeyPatch):
    db = SqliteDB(TABLES)
    db.seed(
        "asset_asset",
        tenant_id=TENANT,
        workspace_id=WS,
        asset_id=AID,
        library_id=LIB,
        asset_type="image",
        file_key="assets/lic/test.png",
        sha256=hashlib.sha256(b"lic").digest(),
        size_bytes=70,
        duration_sec=0,
        tags=json.dumps([]),
        ai_tags=json.dumps([]),
        status="pending",
        version=1,
        uploader="u1",
        license=None,
        auth_expire=None,
        channels=json.dumps([]),
        commercial=1,
        angles_3d=json.dumps([]),
        project_tags=json.dumps([]),
        degraded=0,
        error_code="",
        deleted_at=None,
        created_at=NOW,
        updated_at=NOW,
        revision=1,
        current_version_id=VER,
        rights_status="unknown",
        business_node_id=NODE,
        category_id=None,
    )
    db.seed(
        "asset_asset_version",
        tenant_id=TENANT,
        workspace_id=WS,
        library_id=LIB,
        version_id=VER,
        asset_id=AID,
        version_no=1,
        file_key="assets/lic/test.png",
        sha256=hashlib.sha256(b"lic").digest(),
        size_bytes=70,
        operator="u1",
        object_id="obj_src",
        mime="image/png",
        source_revision=1,
        business_node_id=NODE,
        created_at=NOW,
        updated_at=NOW,
        revision=1,
        note="首版",
        license_snapshot=json.dumps({}),
    )
    db.seed(
        "asset_object_manifest",
        tenant_id=TENANT,
        workspace_id=WS,
        library_id=LIB,
        object_id=EVID,
        bucket_alias="oss",
        object_key="assets/lic/evidence.pdf",
        key_hash=hashlib.sha256(b"assets/lic/evidence.pdf").digest(),
        active_location_id=None,
        size_bytes=10,
        mime="application/pdf",
        object_version="v1",
        purpose="asset",
        status="active",
        owner_service="asset",
        sha256=hashlib.sha256(b"ev").digest(),
        object_etag="etag",
        expires_at=None,
        created_at=NOW,
        updated_at=NOW,
        revision=1,
        business_node_id=NODE,
    )
    monkeypatch.setattr(assets_route, "session_scope", _make_engine(db))
    monkeypatch.setattr(assets_route, "engine_of", lambda _request: object())
    return db


def _body(**over: Any) -> assets_route.LicenseCreateRequest:
    base = dict(
        rights_holder="拾光",
        commercial=True,
        channels=["douyin"],
        evidence_object_id=EVID,
        command_id="cmd-lic-1",
    )
    base.update(over)
    return assets_route.LicenseCreateRequest(**base)


async def _call(
    body: assets_route.LicenseCreateRequest,
    *,
    asset_id: str = AID,
    version_id: str = VER,
) -> assets_route.LicenseView:
    return await assets_route.create_asset_license(
        asset_id, version_id, body, _build_request()
    )


class TestAssetLicenseRoute:
    async def test_create_license_returns_201(self, fake_db: SqliteDB) -> None:
        view = await _call(_body())
        assert view.license_id
        assert view.status == "pending"
        assert view.license_version == 1
        assert view.commercial is True
        assert view.channels == ["douyin"]
        assert view.rights_holder == "拾光"
        # 落库一行，且与回执一致
        assert fake_db.count("asset_asset_license") == 1
        row = fake_db.fetch("asset_asset_license")
        assert row is not None
        assert row["license_id"] == view.license_id
        assert row["status"] == "pending"
        assert row["asset_version_id"] == VER

    async def test_commercial_requires_evidence(self, fake_db: SqliteDB) -> None:
        with pytest.raises(assets_route.ValidationError):
            await _call(_body(evidence_object_id=None))

    async def test_non_commercial_without_evidence_ok(self, fake_db: SqliteDB) -> None:
        view = await _call(_body(commercial=False, evidence_object_id=None))
        assert view.commercial is False
        assert view.status == "pending"
        assert fake_db.count("asset_asset_license") == 1

    async def test_evidence_must_exist(self, fake_db: SqliteDB) -> None:
        with pytest.raises(assets_route.NotFoundError):
            await _call(_body(evidence_object_id="obj_missing"))

    async def test_version_must_belong_to_asset(self, fake_db: SqliteDB) -> None:
        # 另一素材的版本：get_by_id 同时按 asset_id 过滤，应 404 而不是跨素材挂许可
        fake_db.seed(
            "asset_asset_version",
            tenant_id=TENANT,
            workspace_id=WS,
            library_id=LIB,
            version_id="v2",
            asset_id="a2",
            version_no=1,
            file_key="assets/other.png",
            sha256=hashlib.sha256(b"other").digest(),
            size_bytes=10,
            operator="u1",
            object_id="obj_other",
            mime="image/png",
            source_revision=1,
            business_node_id=NODE,
            created_at=NOW,
            updated_at=NOW,
            revision=1,
            note="首版",
            license_snapshot=json.dumps({}),
        )
        with pytest.raises(assets_route.NotFoundError):
            await _call(_body(), version_id="v2")

    async def test_replay_is_idempotent(self, fake_db: SqliteDB) -> None:
        first = await _call(_body())
        second = await _call(_body())
        assert second.license_id == first.license_id
        assert fake_db.count("asset_asset_license") == 1

    async def test_valid_until_must_follow_valid_from(self, fake_db: SqliteDB) -> None:
        bad = _body(
            commercial=False,
            evidence_object_id=None,
            valid_from=NOW + timedelta(days=2),
            valid_until=NOW + timedelta(days=1),
        )
        with pytest.raises(assets_route.ValidationError):
            await _call(bad)
