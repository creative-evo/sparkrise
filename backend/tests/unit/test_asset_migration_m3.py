"""M3 对象迁移（66 §19）：旧驱动对象逐对象搬到目标驱动并读回核对。

覆盖：
- 正常迁移：源读 → 目标写（拒绝覆盖）→ 读回核对 → 换指针（保留逻辑桶，记录活动位置）
- 目标已存在同字节 → 复用并换指针（不重复写）
- 目标已存在不同字节 → 冲突隔离（不覆盖、不换指针）
- 源内容与清单摘要不符 → 失败（不换指针）
- 无 sha256 的对象 → 跳过（不猜）
- 目标驱动不是 oss → 安全跳过
- dry_run → 只盘点不写
- 重复执行 → 已是目标驱动的行不再搬
"""

from __future__ import annotations

import asyncio
import hashlib
from typing import Any

import pytest

from sparkrise.modules.asset.application import migration as mig
from sparkrise.modules.asset.infrastructure.persistence.repositories import (
    ObjectManifestRepository,
)
from tests.unit._sqlite_session import SqliteDB, SqliteSession

TENANT = "tnt_m3"
WS = "ws_m3"
LIB = "lib_m3"

TABLES = (
    "asset_library",
    "asset_object_manifest",
    "asset_object_location",
)

GOOD = b"hello migration payload"
GOOD_SHA = hashlib.sha256(GOOD).hexdigest()


class _Scope:
    tenant_id = TENANT
    account_id = "acc_m3"
    workspace_id = WS
    library_id = LIB

    def require(self, _capability: Any) -> None:
        return None


class _Envelope:
    scope = _Scope()
    payload: dict[str, Any] = {}


class _Presigned:
    url = "https://example.invalid/obj"


class _FakeSource:
    def __init__(self, data: dict[str, bytes]) -> None:
        self.data = data
        self.presigned: list[str] = []

    async def presign_get_internal(self, *, bucket: str, object_key: str, ttl_seconds: int = 60) -> Any:
        self.presigned.append(object_key)
        return _Presigned()


class _FakeTarget:
    """目标驱动替身：head 三态 + put 拒绝覆盖。"""

    def __init__(self) -> None:
        self.objs: dict[tuple[str, str], bytes] = {}
        self.puts: list[str] = []

    async def head_object(self, *, bucket: str, object_key: str) -> dict | None:
        body = self.objs.get((bucket, object_key))
        if body is None:
            from sparkrise.common.storage import ObjectNotFound

            raise ObjectNotFound(message="对象不存在")
        return {"size": len(body), "etag": "etag_" + hashlib.sha256(body).hexdigest()[:8]}

    async def put_object(
        self, *, bucket: str, object_key: str, body: bytes, content_type: str
    ) -> None:
        from sparkrise.common.storage import ObjectWriteFailed

        self.puts.append(object_key)
        if (bucket, object_key) in self.objs:
            raise ObjectWriteFailed(message="拒绝覆盖")
        self.objs[(bucket, object_key)] = body


class _Settings:
    environment = "staging"
    object_driver = "oss"
    object_region = "test"
    object_oss_bucket_asset = "test-assets"


def _seed(db: SqliteDB, *, object_id: str, key: str, sha: str | None, bucket: str = "asset") -> None:
    db.seed(
        "asset_object_manifest",
        object_id=object_id,
        tenant_id=TENANT,
        workspace_id=WS,
        library_id=LIB,
        bucket_alias=bucket,
        object_key=key,
        key_hash=hashlib.sha256(key.encode()).digest(),
        size_bytes=len(GOOD),
        mime="video/mp4",
        purpose="asset",
        status="active",
        owner_service="asset",
        sha256=bytes.fromhex(sha) if sha else None,
        revision=1,
        created_at="2026-12-24 00:00:00.000000",
        updated_at="2026-12-24 00:00:00.000000",
    )


def _run(db: SqliteDB, *, payload: dict[str, Any] | None = None, data: dict[str, bytes] | None = None,
         target: _FakeTarget | None = None) -> tuple[dict[str, Any], _FakeSource, _FakeTarget]:
    source = _FakeSource(data or {})
    tgt = target or _FakeTarget()

    async def _read_source(src, *, bucket, object_key):
        body = tgt.objs.get((bucket, object_key)) if src is tgt else src.data.get(object_key)
        return (body, None) if body is not None else (None, "http_404")

    async def _go() -> dict[str, Any]:
        from sparkrise.common.config.settings import get_settings

        env = _Envelope()
        env.payload = payload or {}
        old_bs = mig.__dict__.get("_BS")
        # 注入设置与存储替身
        import sparkrise.common.config.settings as st

        real = st.get_settings
        st.get_settings = lambda: _Settings()  # type: ignore[assignment]
        import sparkrise.common.storage as storage_mod

        real_s3 = storage_mod.S3ObjectStorage
        real_bos = storage_mod.build_object_storage
        real_rs = mig._read_source_bytes
        storage_mod.S3ObjectStorage = lambda settings: source  # type: ignore[assignment]
        storage_mod.build_object_storage = lambda settings: tgt  # type: ignore[assignment]
        mig._read_source_bytes = _read_source  # type: ignore[assignment]
        db.conn.execute("BEGIN")
        session = SqliteSession(db.conn)
        try:
            res = await mig.handle_migrate_objects(session, env)
            await session.commit()
            return res
        except Exception:
            await session.rollback()
            raise
        finally:
            st.get_settings = real  # type: ignore[assignment]
            storage_mod.S3ObjectStorage = real_s3  # type: ignore[assignment]
            storage_mod.build_object_storage = real_bos  # type: ignore[assignment]
            mig._read_source_bytes = real_rs  # type: ignore[assignment]
        del old_bs

    return asyncio.run(_go()), source, tgt


def _row(db: SqliteDB, object_id: str) -> dict[str, Any]:
    cur = db.conn.execute(
        "SELECT bucket_alias, object_etag, size_bytes, revision FROM asset_object_manifest WHERE object_id = ?",
        (object_id,),
    )
    return dict(zip(("bucket_alias", "object_etag", "size_bytes", "revision"), cur.fetchone()))


class TestMigrationM3:
    def test_migratable_objects_only_active_sealed(self) -> None:
        db = SqliteDB(TABLES)
        _seed(db, object_id="obj_a", key="assets/t/key_a.mp4", sha=GOOD_SHA)
        db.seed(
            "asset_object_manifest",
            object_id="obj_del", tenant_id=TENANT, workspace_id=WS, library_id=LIB,
            bucket_alias="asset", object_key="assets/t/key_d.mp4",
            key_hash=hashlib.sha256(b"key_d").digest(), size_bytes=1, mime="video/mp4",
            purpose="asset", status="deleting", owner_service="asset", sha256=GOOD_SHA,
            revision=1, created_at="2026-12-24 00:00:00.000000", updated_at="2026-12-24 00:00:00.000000",
        )

        async def _go() -> list[dict]:
            db.conn.execute("BEGIN")
            s = SqliteSession(db.conn)
            rows = await ObjectManifestRepository().list_migratable_objects(s, tenant_id=TENANT, limit=50)
            await s.commit()
            return rows

        rows = asyncio.run(_go())
        ids = [r["object_id"] for r in rows]
        assert "obj_a" in ids and "obj_del" not in ids

    def test_migrate_ok_switches_pointer(self) -> None:
        db = SqliteDB(TABLES)
        _seed(db, object_id="obj_a", key="assets/t/key_a.mp4", sha=GOOD_SHA)
        res, source, tgt = _run(db, data={"assets/t/key_a.mp4": GOOD})
        assert res["migrated"] == 1, res
        row = _row(db, "obj_a")
        assert row["bucket_alias"] == "asset"
        assert row["object_etag"].startswith("etag_")
        assert tgt.objs[("asset", "assets/t/key_a.mp4")] == GOOD
        assert tgt.objs[("asset", "assets/t/key_a.mp4")] == GOOD

    def test_migrate_reuses_same_target(self) -> None:
        db = SqliteDB(TABLES)
        _seed(db, object_id="obj_a", key="assets/t/key_a.mp4", sha=GOOD_SHA)
        tgt = _FakeTarget()
        tgt.objs[("asset", "assets/t/key_a.mp4")] = GOOD
        res, _, _ = _run(db, data={"assets/t/key_a.mp4": GOOD}, target=tgt)
        assert res["migrated"] == 1
        assert tgt.puts == []  # 已存在同字节: 不重复写
        assert _row(db, "obj_a")["bucket_alias"] == "asset"

    def test_migrate_target_conflict_no_overwrite(self) -> None:
        db = SqliteDB(TABLES)
        _seed(db, object_id="obj_a", key="assets/t/key_a.mp4", sha=GOOD_SHA)
        tgt = _FakeTarget()
        tgt.objs[("asset", "assets/t/key_a.mp4")] = b"other-bytes"
        res, _, _ = _run(db, data={"assets/t/key_a.mp4": GOOD}, target=tgt)
        assert res["conflict"] == 1
        assert res["migrated"] == 0
        assert tgt.puts == []
        assert _row(db, "obj_a")["bucket_alias"] == "asset"

    def test_migrate_source_sha_mismatch(self) -> None:
        db = SqliteDB(TABLES)
        _seed(db, object_id="obj_a", key="assets/t/key_a.mp4", sha="0" * 64)
        res, _, tgt = _run(db, data={"assets/t/key_a.mp4": GOOD})
        assert res["failed"] == 1
        assert res["details"][0]["reason"] == "source_sha_mismatch"
        assert tgt.puts == []
        assert _row(db, "obj_a")["bucket_alias"] == "asset"

    def test_migrate_skip_no_sha(self) -> None:
        db = SqliteDB(TABLES)
        _seed(db, object_id="obj_a", key="assets/t/key_a.mp4", sha=None)
        res, _, _ = _run(db, data={"assets/t/key_a.mp4": GOOD})
        assert res["skipped"] == 1
        assert res["details"][0]["reason"] == "no_sha256"

    def test_migrate_skips_when_target_not_oss(self) -> None:
        db = SqliteDB(TABLES)
        _seed(db, object_id="obj_a", key="assets/t/key_a.mp4", sha=GOOD_SHA)

        class _S3:
            object_driver = "s3"

        async def _go() -> dict:
            import sparkrise.common.config.settings as st
            real = st.get_settings
            st.get_settings = lambda: _S3()  # type: ignore[assignment]
            db.conn.execute("BEGIN")
            s = SqliteSession(db.conn)
            try:
                return await mig.handle_migrate_objects(s, _Envelope())
            finally:
                st.get_settings = real  # type: ignore[assignment]

        env = _Envelope()
        env.payload = {}
        assert asyncio.run(_go())["status"] == "skipped"

    def test_migrate_dry_run(self) -> None:
        db = SqliteDB(TABLES)
        _seed(db, object_id="obj_a", key="assets/t/key_a.mp4", sha=GOOD_SHA)
        res, _, tgt = _run(db, payload={"dry_run": True}, data={"assets/t/key_a.mp4": GOOD})
        assert res["status"] == "dry_run"
        assert res["candidate"] == 1
        assert tgt.puts == []
        assert _row(db, "obj_a")["bucket_alias"] == "asset"

    def test_migrate_idempotent_second_run(self) -> None:
        db = SqliteDB(TABLES)
        _seed(db, object_id="obj_a", key="assets/t/key_a.mp4", sha=GOOD_SHA)
        # 模拟已迁移到目标：保留逻辑桶，记录活动位置
        _run(db, data={"assets/t/key_a.mp4": GOOD})
        assert _row(db, "obj_a")["bucket_alias"] == "asset"
        # 第二次候选不再包含它
        async def _go() -> list[dict]:
            db.conn.execute("BEGIN")
            s = SqliteSession(db.conn)
            rows = await ObjectManifestRepository().list_migratable_objects(s, tenant_id=TENANT, limit=50)
            await s.commit()
            return rows
        rows = asyncio.run(_go())
        assert rows == []

    def test_register_migrate_task(self) -> None:
        from sparkrise.runtime.celery_app import EXTRA_TASK_SPECS
        from sparkrise.runtime.task_handlers import HANDLER_MAP

        assert EXTRA_TASK_SPECS["sr.asset.migrate.objects"] == ("asset", "parse", "media")
        assert HANDLER_MAP["sr.asset.migrate.objects"] == (
            "sparkrise.modules.asset.application.migration",
            "handle_migrate_objects",
        )
