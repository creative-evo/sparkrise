"""抖音成品媒体读取端口（media_loader）单测（P2）。

不连真实 DB/对象存储：mock repository + storage，验证 loader 的
「定位成品 → 校验状态/版本 → manifest 校验 → 读字节组装」逻辑与 fail-closed。
"""

from __future__ import annotations

import pytest

from sparkrise.common.config.settings import Settings
from sparkrise.common.contracts.errors import ValidationError
from sparkrise.modules.distribution.infrastructure.adapters.media_loader import (
    build_media_loader,
)

VIDEO_KEY = "artifacts/t/production/render/t1/video.mp4"
COVER_KEY = "artifacts/t/production/render/t1/cover.jpg"


def _settings() -> Settings:
    return Settings(
        release_id="test-release",
        db_user="u",
        db_password="p",
        redis_cache_password="p",
        redis_work_password="p",
        object_access_key="ak",
        object_secret_key="sk",
    )


class _FakeSession:
    """替身 ``session_scope``：db 只是占位（repository 已被 mock，忽略它）。"""

    def __init__(self) -> None:
        self.db = object()

    async def __aenter__(self):
        return self.db

    async def __aexit__(self, *args) -> None:
        return None


class _FakeStorage:
    def __init__(self, data: dict[tuple[str, str], bytes]) -> None:
        self._data = data
        self.got: list[tuple[str, str]] = []

    async def get_object(self, *, bucket: str, object_key: str) -> bytes:
        self.got.append((bucket, object_key))
        return self._data[(bucket, object_key)]


def _artifact(**kw):
    base = {
        "status": "ready",
        "archived": False,
        "deleted_at": None,
        "revision": 3,
        "file_key": VIDEO_KEY,
        "object_id": "obj_v",
        "cover_key": None,
        "cover_object_id": None,
    }
    base.update(kw)
    return base


def _manifest(object_key: str = VIDEO_KEY, **kw):
    base = {
        "status": "active",
        "bucket_alias": "artifact",
        "object_key": object_key,
        "owner_service": "asset",
        "purpose": "artifact",
    }
    base.update(kw)
    return base


def _install(monkeypatch: pytest.MonkeyPatch, *, artifact, manifests, location, storage):
    """把 loader 内部的 DB/repository/storage 依赖全部替换成替身。

    ``manifests`` 是 ``object_id -> manifest`` 映射：视频与封面各自的对象清单
    可能不同，loader 按 ``object_id`` 查。
    """
    from sparkrise.common import db as db_mod
    from sparkrise.modules.asset.application import object_location
    from sparkrise.modules.asset.infrastructure.persistence import (
        artifact_repository as ar,
        repositories as repo,
    )
    from sparkrise.runtime import tasks as rt_tasks

    monkeypatch.setattr(rt_tasks, "_engine_or_none", lambda: "fake-engine")
    monkeypatch.setattr(db_mod, "session_scope", lambda engine: _FakeSession())

    async def _get_artifact(self, session, *, tenant_id, artifact_id):
        return artifact

    monkeypatch.setattr(ar.ArtifactRepository, "get", _get_artifact)

    async def _get_manifest(self, session, *, tenant_id, object_id):
        return manifests.get(str(object_id))

    monkeypatch.setattr(repo.ObjectManifestRepository, "get", _get_manifest)

    async def _location(self, session, *, manifest, pending=False):
        return location

    monkeypatch.setattr(repo.ObjectManifestRepository, "location", _location)

    monkeypatch.setattr(
        object_location, "select_storage", lambda settings, alias, loc: storage
    )


async def _run(loader, **kw):
    return await loader(
        artifact_id="art_1",
        artifact_revision=3,
        source_snapshot={},
        tenant_id="tnt_1",
        **kw,
    )


class TestMediaLoaderVideo:
    async def test_video_without_cover(self, monkeypatch: pytest.MonkeyPatch) -> None:
        storage = _FakeStorage({("artifact", VIDEO_KEY): b"mp4-bytes"})
        _install(
            monkeypatch,
            artifact=_artifact(),
            manifests={"obj_v": _manifest()},
            location={"driver": "oss", "region": "cn", "bucket": "b"},
            storage=storage,
        )
        out = await _run(build_media_loader(_settings()))
        assert out["video"] == {"filename": "video.mp4", "content": b"mp4-bytes"}
        assert out["cover"] is None
        assert storage.got == [("artifact", VIDEO_KEY)]

    async def test_video_with_cover(self, monkeypatch: pytest.MonkeyPatch) -> None:
        storage = _FakeStorage(
            {
                ("artifact", VIDEO_KEY): b"mp4-bytes",
                ("artifact", COVER_KEY): b"jpg-bytes",
            }
        )
        _install(
            monkeypatch,
            artifact=_artifact(cover_key=COVER_KEY, cover_object_id="obj_c"),
            manifests={
                "obj_v": _manifest(VIDEO_KEY),
                "obj_c": _manifest(COVER_KEY),
            },
            location={"driver": "oss", "region": "cn", "bucket": "b"},
            storage=storage,
        )
        out = await _run(build_media_loader(_settings()))
        assert out["video"]["content"] == b"mp4-bytes"
        assert out["cover"] == {"filename": "cover.jpg", "content": b"jpg-bytes"}
        assert storage.got == [
            ("artifact", VIDEO_KEY),
            ("artifact", COVER_KEY),
        ]

    async def test_missing_artifact_raises(self, monkeypatch: pytest.MonkeyPatch) -> None:
        _install(
            monkeypatch,
            artifact=None,
            manifests={},
            location=None,
            storage=_FakeStorage({}),
        )
        with pytest.raises(ValidationError, match="不存在"):
            await _run(build_media_loader(_settings()))

    async def test_not_ready_raises(self, monkeypatch: pytest.MonkeyPatch) -> None:
        _install(
            monkeypatch,
            artifact=_artifact(status="pending"),
            manifests={},
            location=None,
            storage=_FakeStorage({}),
        )
        with pytest.raises(ValidationError, match="可外发状态"):
            await _run(build_media_loader(_settings()))

    async def test_archived_raises(self, monkeypatch: pytest.MonkeyPatch) -> None:
        _install(
            monkeypatch,
            artifact=_artifact(archived=True),
            manifests={},
            location=None,
            storage=_FakeStorage({}),
        )
        with pytest.raises(ValidationError, match="可外发状态"):
            await _run(build_media_loader(_settings()))

    async def test_revision_mismatch_raises(self, monkeypatch: pytest.MonkeyPatch) -> None:
        _install(
            monkeypatch,
            artifact=_artifact(revision=9),
            manifests={},
            location=None,
            storage=_FakeStorage({}),
        )
        with pytest.raises(ValidationError, match="版本已变化"):
            await _run(build_media_loader(_settings()))

    async def test_manifest_object_key_mismatch_raises(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _install(
            monkeypatch,
            artifact=_artifact(),
            manifests={"obj_v": _manifest(object_key="artifacts/t/other.mp4")},
            location=None,
            storage=_FakeStorage({}),
        )
        with pytest.raises(ValidationError, match="对象键不一致"):
            await _run(build_media_loader(_settings()))

    async def test_manifest_bucket_not_artifact_raises(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _install(
            monkeypatch,
            artifact=_artifact(),
            manifests={"obj_v": _manifest(bucket_alias="asset")},
            location=None,
            storage=_FakeStorage({}),
        )
        with pytest.raises(ValidationError, match="成品桶"):
            await _run(build_media_loader(_settings()))

    async def test_manifest_not_active_raises(self, monkeypatch: pytest.MonkeyPatch) -> None:
        _install(
            monkeypatch,
            artifact=_artifact(),
            manifests={"obj_v": _manifest(status="pending")},
            location=None,
            storage=_FakeStorage({}),
        )
        with pytest.raises(ValidationError, match="未激活"):
            await _run(build_media_loader(_settings()))
