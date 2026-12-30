"""AS-41 版本许可审核：确定性规则把 ``pending`` 转 ``valid``/``revoked``。

覆盖：approve 通过/拒绝、reject 撤销、非 pending 拒审、If-Match 冲突、
跨素材/缺失 404、幂等重放。真 SQL（DDL 转 sqlite）+ 真仓储 + 路由函数直接调用。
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

TENANT = "t-rev"
WS = "w-rev"
LIB = "lib-rev"
NODE = "nod-rev"
AID = "a1"
VER = "v1"
LIC = "lic_rev1"
EVID = "obj_ev"
NOW = datetime(2026, 12, 30, 12, 0, tzinfo=UTC)

TABLES = (
    "asset_asset",
    "asset_asset_version",
    "asset_object_manifest",
    "asset_asset_license",
    "asset_idempotency_record",
    "asset_audit_record",
)


def _make_engine(db: SqliteDB):
    factory = db.session_factory()

    @asynccontextmanager
    async def fake_scope(_engine: Any):
        cm = factory()
        async with cm as session:
            yield session

    return fake_scope


def _build_request(revision: str = "1") -> Request:
    async def receive() -> dict[str, Any]:
        return {"type": "http.request", "body": b"", "more_body": False}

    req = Request(
        {
            "type": "http",
            "method": "POST",
            "path": f"/api/v1/asset/assets/{AID}/versions/{VER}/licenses/{LIC}/review",
            "headers": Headers({"if-match": revision}).raw,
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


def _seed_license(
    db: SqliteDB,
    *,
    status: str = "pending",
    commercial: bool = True,
    evidence_object_id: str | None = EVID,
    revision: int = 1,
) -> None:
    db.seed(
        "asset_asset_license",
        license_id=LIC,
        tenant_id=TENANT,
        workspace_id=WS,
        asset_version_id=VER,
        license_version=1,
        commercial=1 if commercial else 0,
        valid_from=None,
        valid_until=None,
        channels=json.dumps(["douyin"]),
        rights_holder="拾光",
        evidence_object_id=evidence_object_id,
        status=status,
        created_at=NOW,
        updated_at=NOW,
        revision=revision,
    )


def _body(**over: Any) -> assets_route.LicenseReviewRequest:
    base = dict(decision="approve", command_id="cmd-rev-1")
    base.update(over)
    return assets_route.LicenseReviewRequest(**base)


async def _call(
    body: assets_route.LicenseReviewRequest,
    *,
    revision: str = "1",
    license_id: str = LIC,
) -> assets_route.LicenseView:
    return await assets_route.review_asset_license(
        AID, VER, license_id, body, _build_request(revision)
    )


class TestAssetLicenseReview:
    async def test_approve_pending_to_valid(self, fake_db: SqliteDB) -> None:
        _seed_license(fake_db)
        view = await _call(_body())
        assert view.status == "valid"
        assert view.license_id == LIC
        row = fake_db.fetch("asset_asset_license")
        assert row["status"] == "valid"
        assert row["revision"] == 2  # 转换递增 revision

    async def test_reject_pending_to_revoked(self, fake_db: SqliteDB) -> None:
        _seed_license(fake_db)
        view = await _call(_body(decision="reject"))
        assert view.status == "revoked"

    async def test_approve_commercial_without_ready_evidence_422(
        self, fake_db: SqliteDB
    ) -> None:
        # 建版后证据对象消失/失活：确定性规则应拦下，不许 approve 落 valid
        _seed_license(fake_db, evidence_object_id="obj_missing")
        with pytest.raises(assets_route.ReviewRejectedError):
            await _call(_body())
        row = fake_db.fetch("asset_asset_license")
        assert row["status"] == "pending"  # 422 不回退状态

    async def test_review_non_pending_conflict(self, fake_db: SqliteDB) -> None:
        _seed_license(fake_db, status="valid")
        with pytest.raises(assets_route.ConflictError):
            await _call(_body())

    async def test_review_wrong_revision_409(self, fake_db: SqliteDB) -> None:
        _seed_license(fake_db, revision=1)
        with pytest.raises(assets_route.RevisionMismatchError):
            await _call(_body(), revision="2")

    async def test_review_missing_license_404(self, fake_db: SqliteDB) -> None:
        _seed_license(fake_db)
        with pytest.raises(assets_route.NotFoundError):
            await _call(_body(), license_id="lic_missing")

    async def test_replay_is_idempotent(self, fake_db: SqliteDB) -> None:
        _seed_license(fake_db)
        first = await _call(_body())
        second = await _call(_body())
        assert second.status == first.status == "valid"
        assert fake_db.count("asset_asset_license") == 1
