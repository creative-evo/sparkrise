"""AS-40 带可选元数据（tags/channels/license 等）时不再 409。

## 缺陷回顾

`AS-40` 首建主档后，若请求带了可选元数据，走 `update_metadata` 白名单通道写回
（该 UPDATE 会 ``revision = revision + 1``）。随后同事务登记首版并回填
``current_version_id``，但 CAS 用的还是建档时的旧 ``created.revision``（1），
而行上已是 2 → `ConflictError`「素材已被修改」。

结果：**所有带 tags/channels 的 AS-40 全 409**；不带元数据的才 201。

## 修法

`AssetRepository.update_metadata` 返回更新后的修订号（`expected_revision + 1`），
`create_asset` 用返回值续做 `set_current_version` 的 CAS。

## 回归证据

真 SQL（DDL 转 sqlite）+ 真仓储 + 路由函数 `create_asset` 直接调用：

1. 带 tags/channels 的 AS-40 → 201，素材落库、首版落库、`current_version_id` 回填；
2. 不带元数据 → 201（原有行为不回归）；
3. 重复 AS-40（同 file_key 幂等 replay）→ 200 原档，不新建第二条。

变异验证：把 `revision = await repo.update_metadata(...)` 的返回值弃掉、CAS 用
`created.revision`，`test_metadata_create_returns_201` 立刻 409 变红。
"""

from __future__ import annotations

import hashlib
import json
from contextlib import asynccontextmanager
from sparkrise.modules.asset.api.routes.shared import Scope
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import pytest
from starlette.datastructures import Headers
from starlette.requests import Request

from sparkrise.modules.asset.api.routes import assets as assets_route
from tests.unit._sqlite_session import SqliteDB

TENANT = "t-as40"
WS = "w-as40"
LIB = "lib-as40"
NODE = "nod-as40"
NOW = datetime(2026, 12, 25, 12, 0, tzinfo=UTC)

TABLES = (
    "asset_library",
    "asset_business_node",
    "asset_object_manifest",
    "asset_asset",
    "asset_asset_version",
    "asset_asset_license",
    "asset_asset_reference",
    "asset_category",
    "asset_idempotency_record",
    "asset_brand_profile",
    "asset_company_profile",
    "asset_product_profile",
    # 66 扩展表：AS-40 首版登记走 seal（asset_object_transfer）与对象位置（asset_object_location）
    "asset_object_transfer",
    "asset_object_location",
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
            "path": "/api/v1/asset/assets",
            "headers": Headers({"idempotency-key": "idem-as40"}).raw,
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
        "asset_library",
        tenant_id=TENANT,
        workspace_id=WS,
        library_id=LIB,
        library_name="主库",
        status="enabled",
        created_at=NOW,
        updated_at=NOW,
        revision=1,
    )
    db.seed(
        "asset_business_node",
        tenant_id=TENANT,
        workspace_id=WS,
        library_id=LIB,
        node_id=NODE,
        parent_node_id=None,
        node_type_code="brand",
        display_name="品牌",
        attributes=json.dumps({}),
        status="active",
        deleted_at=None,
        created_at=NOW,
        updated_at=NOW,
        revision=1,
    )
    db.seed(
        "asset_object_manifest",
        tenant_id=TENANT,
        workspace_id=WS,
        library_id=LIB,
        object_id="obj_a",
        bucket_alias="oss",
        object_key="assets/as40/test.png",
        key_hash=hashlib.sha256(b"assets/as40/test.png").digest(),
        size_bytes=70,
        mime="image/png",
        purpose="asset",
        status="active",
        owner_service="asset",
        sha256=hashlib.sha256(b"as40").digest(),
        active_location_id="loc_a",
        object_version="v1",
        object_etag="etag-a",
        revision=1,
        created_at=NOW,
        updated_at=NOW,
    )
    # 66 专项 CODE-093：AS-40 首版登记前必须已有 AS-09 上传验证留下的 seal 与已核位置。
    db.seed(
        "asset_object_location",
        location_id="loc_a",
        tenant_id=TENANT,
        created_at=NOW,
        updated_at=NOW,
        revision=1,
        object_id="obj_a",
        driver="minio",
        storage_config_id="cfg_default",
        region="us-east-1",
        bucket="sparkrise-asset",
        object_key="assets/as40/test.png",
        key_hash=hashlib.sha256(b"assets/as40/test.png").digest(),
        object_version="v1",
        object_etag="etag-a",
        size_bytes=70,
        sha256=hashlib.sha256(b"as40").digest(),
        verified_at=NOW,
        status="verified",
    )
    db.seed(
        "asset_object_transfer",
        transfer_id="seal_a",
        tenant_id=TENANT,
        created_at=NOW,
        updated_at=NOW,
        revision=1,
        attempt=0,
        claim_epoch=0,
        deadline_at=NOW,
        batch_id="run_a",
        object_id="obj_a",
        upload_intent_id="obj_a",
        target_location_id="loc_a",
        kind="seal",
        generation=1,
        expected_revision=1,
        source_snapshot=json.dumps({
            "purpose": "asset", "library_id": LIB, "workspace_id": WS,
            "sha256": hashlib.sha256(b"as40").digest().hex(),
        }),
        status="verified",
    )
    monkeypatch.setattr(assets_route, "session_scope", _make_engine(db))
    monkeypatch.setattr(assets_route, "engine_of", lambda _request: object())
    return db


async def _call_create(body: Any):
    request = _build_request()
    response = SimpleNamespace(status_code=201)
    request.scope["__sr_scope"] = Scope(
        tenant_id=TENANT,
        account_id="u1",
        workspace_id=WS,
        library_id=LIB,
        capabilities=frozenset({"asset_manage"}),
    )
    return await assets_route.create_asset(body, request, response)


def _body(**over: Any) -> assets_route.AssetCreateRequest:
    base = dict(
        upload_intent_id="obj_a",
        asset_type="image",
        business_node_id=NODE,
        command_id="cmd-as40-1",
    )
    base.update(over)
    return assets_route.AssetCreateRequest(**base)


class TestAs40MetadataRevision:
    async def test_metadata_create_returns_201(self, fake_db: SqliteDB) -> None:
        """带 tags/channels：修复前 409 ConflictError；修复后 201 且主档/首版都落库。"""
        view = await _call_create(
            _body(tags=["e2e"], channels=["douyin"], license="commercial")
        )
        assert view.asset_id
        # 主档 + 首版都必须在（同事务）
        assert fake_db.count("asset_asset") == 1
        assert fake_db.count("asset_asset_version") == 1
        v1 = fake_db.fetch("asset_asset_version")
        assert v1 is not None
        # 指针已回填到首版
        row = fake_db.fetch("asset_asset")
        assert row is not None
        assert row["current_version_id"] == v1["version_id"]
        # revision = 建档(1) + 元数据(1) + 回填指针(1) = 3
        assert int(row["revision"]) == 3

    async def test_plain_create_returns_201(self, fake_db: SqliteDB) -> None:
        """不带元数据：原有 201 行为不回归。"""
        view = await _call_create(_body())
        assert view.asset_id
        assert fake_db.count("asset_asset") == 1
        assert fake_db.count("asset_asset_version") == 1

    async def test_replay_is_idempotent(self, fake_db: SqliteDB) -> None:
        """同参数同幂等键重放 AS-40：第二次 200 返回原档、不新建第二条。

        66 专项（CODE-093）把 AS-40 改为先持久化意图绑定（binding_for_intent）：
        幂等键相同且请求体相同才算重放（200 原档）；幂等键相同但请求体变了必须
        报 ``IdempotencyKeyReusedError``（见 test_changed_payload_rejected）。
        """
        first = await _call_create(_body(tags=["e2e"], channels=["douyin"]))
        second = await _call_create(_body(tags=["e2e"], channels=["douyin"]))
        assert second.asset_id == first.asset_id
        assert fake_db.count("asset_asset") == 1
        assert fake_db.count("asset_asset_version") == 1

    async def test_changed_payload_rejected(self, fake_db: SqliteDB) -> None:
        """同幂等键、不同请求体 → 拒绝（66 专项幂等键复用保护）。"""
        await _call_create(_body(tags=["e2e"], channels=["douyin"]))
        with pytest.raises(assets_route.IdempotencyKeyReusedError):
            await _call_create(_body(command_id="cmd-as40-2"))
