"""`AS-10` 放开 ``project_tags`` + 「解析重试用 AS-16 重放」的契约测试。

## 这份文件在证明什么

1. `AS-10` PATCH 带 ``project_tags`` 时，仓储 `update_metadata` 真正生成的
   SQL 里是 ``project_tags = CAST(:v0 AS JSON)``——**断言的是 SQL 文本本身**，
   不是把期望值另抄一遍（抄一遍的测试在仓储改成别的写法时照样绿）。
2. JSON NOT NULL 列「清空」写的是 ``[]`` 而不是 ``NULL``（后者会撞
   ``Column 'project_tags' cannot be null``）。
3. 白名单没有被放开过头：``status`` 这类自有状态机的列仍被拒。
4. 解析重试**没有**新接口：它复用 `AS-16` ``POST /ai/assets/ingest``，
   所以重试的载荷契约 = ``object_key`` + **完整 64 位小写 hex** sha256 +
   ``asset_version_no``。这条断言解释了前端为什么必须先取版本行
   （``GET /assets/{id}/versions``）才能重试——素材行上的 ``sha256_hex``
   在「替换版本」之后**不会**跟着变（``set_current_version`` 只改指针）。

## 怎么跑真 SQL

表结构从 ``db/ddl-DB-0*.sql`` 转出（``_sqlite_session.sqlite_table_ddl``），
列名写错直接 ``no such column``。``CAST(x AS JSON)`` 在执行时被换成 ``x``
（sqlite 没有 JSON 类型），但**断言用的是替换前的原文**——见
``RecordingSession.raw``。
"""

from __future__ import annotations

import asyncio
import json
from contextlib import asynccontextmanager
from typing import Any

import pytest
from pydantic import ValidationError as PydanticValidationError

from sparkrise.common.contracts.errors import ValidationError
from sparkrise.modules.asset.api.routes import assets as assets_route
from sparkrise.modules.asset.api.routes.ai_paths import IngestRequest
from sparkrise.modules.asset.infrastructure.persistence.repositories import (
    _ASSET_METADATA_COLUMNS,
    AssetRepository,
)
from tests.unit._sqlite_session import SqliteDB, SqliteSession

TENANT = "tnt_tag"
WS = "ws_tag"
LIB = "lib_tag"
NODE = "nod_tag"
SHA = bytes(range(32))

TABLES = ("asset_asset",)


# ---------------------------------------------------------------------------
# 夹具
# ---------------------------------------------------------------------------


class RecordingSession(SqliteSession):
    """执行真 SQL，同时留下**替换 CAST 之前**的原文。

    ``_sqlite_session`` 执行时会去掉 ``CAST(x AS JSON)``（sqlite 没有 JSON
    类型），所以「SQL 里到底有没有 CAST」只能在进替身之前抓。
    """

    def __init__(self, conn: Any) -> None:
        super().__init__(conn)
        self.raw: list[tuple[str, dict[str, Any]]] = []

    async def execute(self, stmt: Any, params: dict[str, Any] | None = None):  # type: ignore[override]
        self.raw.append((getattr(stmt, "text", str(stmt)), dict(params or {})))
        return await super().execute(stmt, params)


class _Scope:
    tenant_id = TENANT

    def require(self, _capability: Any) -> None:
        return None


@pytest.fixture()
def db() -> Any:
    database = SqliteDB(TABLES)
    database.conn.commit()
    yield database
    database.close()


def _run(coro: Any) -> Any:
    return asyncio.run(coro)


async def _seed_asset(database: SqliteDB) -> dict[str, Any]:
    """真仓储建一条素材（不手抄 INSERT，避免列漂移）。"""
    session = SqliteSession(database.conn)
    asset = await AssetRepository().create(
        session,
        tenant_id=TENANT,
        workspace_id=WS,
        library_id=LIB,
        asset_type="image",
        file_key=f"asset/{LIB}/{SHA.hex()}.png",
        sha256=SHA,
        uploader="acc_tag",
        business_node_id=NODE,
        size_bytes=2048,
    )
    await session.commit()
    return {"asset_id": asset.asset_id, "revision": asset.revision}


def _patch_with(
    database: SqliteDB,
    asset_id: str,
    *,
    expected_revision: int,
    metadata: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[Any, RecordingSession]:
    session = RecordingSession(database.conn)

    @asynccontextmanager
    async def _cm():  # type: ignore[no-untyped-def]
        try:
            yield session
        except Exception:
            await session.rollback()
            raise

    monkeypatch.setattr(assets_route, "session_scope", lambda _engine: _cm(), raising=True)
    monkeypatch.setattr(assets_route, "engine_of", lambda _request: None, raising=True)
    monkeypatch.setattr(
        assets_route, "current_scope", lambda _request: _Scope(), raising=True
    )
    monkeypatch.setattr(
        assets_route,
        "if_match_revision",
        lambda _request: expected_revision,
        raising=True,
    )

    body = assets_route.AssetPatchRequest(**metadata)
    view = _run(
        assets_route.patch_asset(
            asset_id=asset_id, body=body, request=None  # type: ignore[arg-type]
        )
    )
    return view, session


def _update_sql(session: RecordingSession) -> tuple[str, dict[str, Any]]:
    for sql, params in session.raw:
        if "UPDATE asset_asset" in sql:
            return sql, params
    raise AssertionError(f"没有发出 UPDATE asset_asset：{[s for s, _ in session.raw]}")


# ---------------------------------------------------------------------------
# 一、project_tags 进 SQL 且走 CAST(... AS JSON)
# ---------------------------------------------------------------------------


class TestProjectTagsWritable:
    def test_patch_writes_cast_json_and_persists(
        self, db: SqliteDB, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        seeded = _run(_seed_asset(db))

        view, session = _patch_with(
            db,
            seeded["asset_id"],
            expected_revision=seeded["revision"],
            metadata={"project_tags": ["双十一", "新品"]},
            monkeypatch=monkeypatch,
        )

        sql, params = _update_sql(session)
        # 断言的是仓库里那份 SQL 的原文（不是另抄一遍期望值）
        assert "project_tags = CAST(:v0 AS JSON)" in sql, sql
        assert json.loads(params["v0"]) == ["双十一", "新品"]
        # 真落库：读回来是同一份数组
        assert view.project_tags == ["双十一", "新品"]
        row = db.fetch("asset_asset", tenant_id=TENANT, asset_id=seeded["asset_id"])
        assert row is not None
        assert json.loads(row["project_tags"]) == ["双十一", "新品"]

    def test_clearing_writes_empty_array_not_null(
        self, db: SqliteDB, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """`JSON NOT NULL`：清空只能写 ``[]``；写 NULL 会被 MySQL 直接拒绝。"""
        seeded = _run(_seed_asset(db))
        _patch_with(
            db,
            seeded["asset_id"],
            expected_revision=seeded["revision"],
            metadata={"project_tags": ["旧标签"]},
            monkeypatch=monkeypatch,
        )
        revision = db.fetch(
            "asset_asset", tenant_id=TENANT, asset_id=seeded["asset_id"]
        )["revision"]

        view, session = _patch_with(
            db,
            seeded["asset_id"],
            expected_revision=int(revision),
            metadata={"project_tags": []},
            monkeypatch=monkeypatch,
        )

        _, params = _update_sql(session)
        assert params["v0"] == "[]"
        assert params["v0"] != "null"
        assert view.project_tags == []
        row = db.fetch("asset_asset", tenant_id=TENANT, asset_id=seeded["asset_id"])
        assert row["project_tags"] == "[]"

    def test_explicit_none_becomes_empty_array(
        self, db: SqliteDB, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """``project_tags: null`` 也落成 ``[]``：仓储对 JSON 列的「清空」只有一种写法。"""
        seeded = _run(_seed_asset(db))
        _, session = _patch_with(
            db,
            seeded["asset_id"],
            expected_revision=seeded["revision"],
            metadata={"project_tags": None},
            monkeypatch=monkeypatch,
        )
        _, params = _update_sql(session)
        assert params["v0"] == "[]"


# ---------------------------------------------------------------------------
# 二、白名单没有被放开过头
# ---------------------------------------------------------------------------


class TestWhitelistStaysNarrow:
    def test_unknown_column_still_rejected(self, db: SqliteDB) -> None:
        seeded = _run(_seed_asset(db))
        session = SqliteSession(db.conn)
        with pytest.raises(ValidationError) as excinfo:
            _run(
                AssetRepository().update_metadata(
                    session,
                    tenant_id=TENANT,
                    asset_id=seeded["asset_id"],
                    expected_revision=seeded["revision"],
                    fields={"status": "ready"},
                )
            )
        assert "status" in excinfo.value.message

    def test_status_columns_absent_from_whitelist(self) -> None:
        """``project_tags`` 进去了，但 ``status``/``sha256`` 这些必须留在外面。"""
        assert "project_tags" in _ASSET_METADATA_COLUMNS
        for forbidden in ("status", "sha256", "current_version_id", "error_code"):
            assert forbidden not in _ASSET_METADATA_COLUMNS

    def test_patch_dto_rejects_unknown_field(self) -> None:
        with pytest.raises(PydanticValidationError):
            assets_route.AssetPatchRequest(status="ready")


# ---------------------------------------------------------------------------
# 三、解析重试 = AS-16 重放：载荷契约
# ---------------------------------------------------------------------------


class TestRetryPayloadIsIngestContract:
    """重试没有新接口，就是再发一次 `AS-16` ingest。

    所以「重试需要哪些字段」由 `IngestRequest` 决定，而不是前端自己定：

    | 字段 | 从哪来 | 为什么不能省 |
    | --- | --- | --- |
    | ``object_key`` | 版本行的 ``file_key`` | 服务端按它在**本库**定位主档 + 版本，不凭 key 猜对象 |
    | ``sha256`` | 版本行的 ``sha256_hex`` | 与对象清单里服务端验过的值比对，对不上就是「换了文件」 |
    | ``asset_version_no`` | 版本行的 ``version_no`` | 精确锁定不可变版本，不拿「最新」顶替 |

    **不能用素材行的 ``sha256_hex``**：``set_current_version`` 只改
    ``current_version_id`` 指针，素材行的 sha/大小不跟着变。替换过版本的
    素材用素材行 sha 重放会 409（「sha256 与该对象服务端校验值不一致」）。
    """

    def _body(self, **overrides: Any) -> dict[str, Any]:
        body = {
            "object_key": f"asset/{LIB}/{SHA.hex()}.png",
            "sha256": SHA.hex(),
            "asset_version_no": 1,
        }
        body.update(overrides)
        return body

    def test_full_payload_accepted(self) -> None:
        model = IngestRequest(**self._body())
        assert model.asset_version_no == 1

    @pytest.mark.parametrize("missing", ["object_key", "sha256", "asset_version_no"])
    def test_each_field_is_required(self, missing: str) -> None:
        body = self._body()
        body.pop(missing)
        with pytest.raises(PydanticValidationError):
            IngestRequest(**body)

    def test_sha256_must_be_lowercase_hex_64(self) -> None:
        for bad in (SHA.hex().upper(), SHA.hex()[:32]):
            with pytest.raises(PydanticValidationError):
                IngestRequest(**self._body(sha256=bad))
