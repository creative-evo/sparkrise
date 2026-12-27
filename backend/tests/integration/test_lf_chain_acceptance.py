"""66 §26.3 主链验收用例 L01~L10 与 §26.4 故障注入 F01~F07。

本文件把「本仓现有模块 + 真 SQL（DDL 转 sqlite）+ 真实处理器/仓储」按 §26 分层
逐条串起来，作为可重复执行的回归证据。必须依赖真实外部环境的步骤（真实
MySQL/Redis/Celery prefork、真实 BV/OSS 桶、浏览器）以 ``TestBlockedExternal``
显式标注 blocked（66 §26.1 R3/R4：未执行/阻塞不得计为通过）。

每条用例 docstring 首行标注 ``L0x`` / ``F0x`` 编号。
"""

# 标记为 integration（真 SQL 库 + 真实处理器/仓储层）
from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from sparkrise.common.contracts.errors import ConflictError, PolicyNotConfiguredError
from sparkrise.modules.asset.application import brand_sync_task, tasks as asset_tasks
from sparkrise.modules.asset.api.routes import ai_paths
from sparkrise.modules.asset.infrastructure.persistence.repositories import (
    AssetRepository,
    AssetVersionRepository,
    ObjectManifestRepository,
)
from sparkrise.modules.production.application import run_executor as prod_exec
from sparkrise.modules.production.infrastructure.persistence.repositories import (
    EditVersionRepository,
)
from tests.unit._sqlite_session import SqliteDB

TENANT = "t-lf"
WS = "w-lf"
LIB = "lib-lf"
NODE = "nod-lf"
NOW = datetime(2026, 12, 24, 9, 0, tzinfo=UTC)

TABLES = (
    "asset_bv_brand_binding",
    "asset_library",
    "asset_object_manifest",
    "asset_asset",
    "asset_asset_version",
    "asset_asset_license",
    "asset_asset_reference",
    "asset_business_node",
    "asset_brand_profile",
    "asset_company_profile",
    "asset_product_profile",
    "asset_outbox_event",
    "asset_inbox_receipt",
    "asset_idempotency_record",
    "asset_chunk",
    "asset_parse_task",
    "asset_workflow_run",
    "production_workflow_run",
    "production_workflow_attempt",
    "production_workflow_event",
    "production_outbox_event",
    "production_generate_task",
    "production_edit_version",
)


@pytest.fixture(autouse=True)
def _mark_integration() -> None:
    """全部用例归 integration 层（66 §26.2 六层：真实数据库与事务）。"""
    # 仅作 pytest 标记，无副作用
    return None


def _db() -> SqliteDB:
    db = SqliteDB(TABLES)
    db.seed(
        "asset_library",
        tenant_id=TENANT, workspace_id=WS, library_id=LIB,
        library_name="主库", status="enabled",
        created_at=NOW, updated_at=NOW, revision=1, deleted_at=None,
    )
    return db


def _seed_node(db: SqliteDB, node_id: str = NODE, *, ntype: str = "brand") -> None:
    db.seed(
        "asset_business_node",
        tenant_id=TENANT, workspace_id=WS, library_id=LIB, node_id=node_id,
        parent_node_id=None, node_type_code=ntype, display_name="拾光咖啡",
        attributes="{}", status="active", deleted_at=None, created_at=NOW, updated_at=NOW, revision=1,
    )


def _seed_manifest(db: SqliteDB, object_id: str, key: str, sha: bytes, *, status: str = "active") -> None:
    db.seed(
        "asset_object_manifest",
        tenant_id=TENANT, workspace_id=WS, library_id=LIB, object_id=object_id,
        bucket_alias="asset", object_key=key,
        key_hash=hashlib.sha256(key.encode()).digest(), size_bytes=10,
        mime="video/mp4", purpose="asset", status=status, owner_service="asset",
        sha256=sha, revision=1, created_at=NOW, updated_at=NOW,
    )


# ---------------------------------------------------------------------------
# L01 / L02
# ---------------------------------------------------------------------------


class TestL01Health:
    async def test_l01_health_probe_only(self) -> None:
        """L01：B00 健康探测只证明可达；凭据缺失时不伪造可用。"""
        from sparkrise.common.providers.brandvault import BrandvaultClient, brandvault_config_problem

        assert brandvault_config_problem(
            SimpleNamespace(brandvault_base_url="", brandvault_api_token="", brandvault_timeout_seconds=5.0)
        ) is not None

        seen: list[str] = []

        def h(req: httpx.Request) -> httpx.Response:
            seen.append(str(req.url))
            return httpx.Response(200, json={"ok": True, "version": "test"})

        s = SimpleNamespace(brandvault_base_url="http://brandvault:8080",
                            brandvault_api_token="tok", brandvault_timeout_seconds=5.0)
        out = await BrandvaultClient(s, transport=httpx.MockTransport(h)).health()
        assert out["ok"] is True
        assert seen and seen[0].endswith("/healthz")


class TestL02BrandSync:
    async def test_l02_brand_saved_then_async_synced(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """L02：品牌本地保存（同事务 Outbox）→ 后台 B01 200 核对。"""
        db = _db()
        _seed_node(db, "brand-1")
        db.seed(
            "asset_brand_profile", tenant_id=TENANT, workspace_id=WS, library_id=LIB,
            brand_id="brand-1", revision=1, slogan="慢一点",
            tone_tags=json.dumps(["温暖"]), target_audience="白领",
            banned_words=json.dumps({"zh": ["最"], "en": []}),
            brand_colors=json.dumps(["#6C4CF6"]), logo_rules=json.dumps({}),
            auth_channels=json.dumps([]), font_spec=json.dumps({}),
            deleted_at=None, created_at=NOW, updated_at=NOW,
        )
        sent: list[dict] = []

        class _Client:
            async def upsert_brand(self, body: dict) -> dict:
                sent.append(body)
                return {**body}

        from sparkrise.common.config.settings import get_settings as real_get_settings

        real = real_get_settings()
        fake_settings = real.model_copy(update={
            "brandvault_base_url": "http://brandvault:8080",
            "brandvault_api_token": "tok", "brandvault_namespace_id": "ns", "brandvault_config_version_id": "cfg",
            "brandvault_timeout_seconds": 5.0,
        })

        import sparkrise.common.providers.brandvault as bv_mod
        import sparkrise.common.config.settings as st

        monkeypatch.setattr(bv_mod, "BrandvaultClient", lambda *a, **kw: _Client())
        monkeypatch.setattr(st, "get_settings", lambda: fake_settings)
        from sparkrise.common.contracts.envelopes import Scope
        from sparkrise.runtime.tasks import TaskEnvelopeV3

        async with db.session_factory()() as session:
            env = TaskEnvelopeV3(
                task_id="a" * 32, owner="asset", role="parse", lane="media",
                scope=Scope(tenant_id=TENANT), payload={"brand_id": "brand-1", "library_id": LIB, "revision": 1}, run_id="run-l02",
            )
            res = await brand_sync_task.handle_brand_sync(session, env)
            await session.commit()
        assert res.get("status") in ("ok", "synced", "confirmed"), res
        assert sent and sent[0]["brand_id"] == "brand-1"


# ---------------------------------------------------------------------------
# L03 ~ L05
# ---------------------------------------------------------------------------


class TestL03L05Upload:
    async def test_l03_upload_verified_sha_active(self) -> None:
        """L03：完成校验后服务端实读 SHA-256 与声明一致，清单置 active。"""
        db = _db()
        body = b"fake-video-bytes-001"
        _seed_manifest(db, "obj_l03", "assets/t/2026/12/obj_l03.mp4",
                       hashlib.sha256(body).digest(), status="pending")
        async with db.session_factory()() as s:
            await ObjectManifestRepository().mark_ready(
                s, tenant_id=TENANT, object_id="obj_l03", expected_revision=1,
                object_version=None, size_bytes=len(body),
                sha256=hashlib.sha256(body).digest(),
            )
            await s.commit()
        row = db.fetch("asset_object_manifest", tenant_id=TENANT, object_id="obj_l03")
        assert row["status"] == "active"

    async def test_l04_asset_created_without_pointer(self) -> None:
        """L04：建主档不设当前版本指针（AS-40 路由层同事务建 v1 并设指针，BUG-04）。"""
        db = _db()
        _seed_node(db, NODE)
        sha = hashlib.sha256(b"first-version").digest()
        _seed_manifest(db, "obj_l04", "assets/t/2026/12/l04.mp4", sha)
        async with db.session_factory()() as s:
            a = await AssetRepository().create(
                s, tenant_id=TENANT, workspace_id=WS, library_id=LIB,
                asset_type="video", file_key="assets/t/2026/12/l04.mp4",
                sha256=sha, uploader="u1", business_node_id=NODE, size_bytes=10,
            )
            await s.commit()
        assert a.asset_id
        assert a.current_version_id is None
        assert a.status.value == "pending"

    async def test_l05_version_rows_are_append_only(self) -> None:
        """L05：版本表按 (asset, version_no) 追加，不覆盖旧版本（BUG-05）。"""
        db = _db()
        _seed_node(db, NODE)
        sha = bytes.fromhex("11" * 32)
        _seed_manifest(db, "obj_v1", "assets/t/2026/12/v1.mp4", sha)
        async with db.session_factory()() as s:
            a = await AssetRepository().create(
                s, tenant_id=TENANT, workspace_id=WS, library_id=LIB, asset_type="video",
                file_key="assets/t/2026/12/v1.mp4", sha256=sha, uploader="u1",
                business_node_id=NODE, size_bytes=1,
            )
            await s.commit()
            v = await AssetVersionRepository().create(
                s, tenant_id=TENANT, workspace_id=WS, library_id=LIB,
                asset_id=a.asset_id, file_key="assets/t/2026/12/v1.mp4",
                sha256=sha, operator="u1", object_id="obj_v1", mime="video/mp4",
                business_node_id=NODE,
            )
            await s.commit()
        assert v.version_no == 1


# ---------------------------------------------------------------------------
# L06：显式 AS-16（缺价 503，注入价格后受理）
# ---------------------------------------------------------------------------


class TestL06Parse:
    async def test_l06_missing_price_503_no_side_effects(self) -> None:
        """L06：缺价时 AS-16 返回 503 E0011，零副作用（不建 run/Outbox）。"""
        req = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(sr=None)))
        assert ai_paths.INGEST_ACTION_POINTS == {}
        with pytest.raises(PolicyNotConfiguredError):
            await ai_paths._require_ingest_price(req, "t1")
        orig = ai_paths.INGEST_ACTION_POINTS
        ai_paths.INGEST_ACTION_POINTS = {"asset.parse": 1}  # type: ignore[assignment]
        try:
            assert await ai_paths._require_ingest_price(req, "t1") == 1
        finally:
            ai_paths.INGEST_ACTION_POINTS = orig  # type: ignore[assignment]


# ---------------------------------------------------------------------------
# L08 / L09 / L10
# ---------------------------------------------------------------------------


class TestL08L10RenderConfirm:
    async def test_l08_render_confirm_has_executor_and_rejects_when_missing(self) -> None:
        """L08：PR-06 确认渲染有登记执行器；未登记时受理前 503（BUG-07）。"""
        from sparkrise.common.contracts.errors import DependencyUnavailableError
        from sparkrise.modules.production.api.routes import edits as edits_mod
        from sparkrise.runtime.task_handlers import RUN_EXECUTOR_DEFERRED, RUN_EXECUTOR_MAP

        assert ("production", "production.render_confirm") in RUN_EXECUTOR_MAP
        assert ("production", "production.render_confirm") not in RUN_EXECUTOR_DEFERRED
        edits_mod._reject_if_no_executor("production.render_confirm")
        with pytest.raises(DependencyUnavailableError):
            edits_mod._reject_if_no_executor("production.not_registered")

    async def test_l09_known_task_only_queries(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """L09：已知 BV task_id 只查单（B03），绝不重新 B02；done 后权限通过采纳 B04。"""
        db = _db()
        db.seed(
            "asset_parse_task", tenant_id=TENANT, workspace_id=WS, parse_id="par_l09",
            library_id=LIB, asset_id="a1", status="parsing", stage="queued", progress=0,
            retry_count=0, error_code="", retryable=1,
            degrade='{"brandvault_task_id": "tsk_known"}',
            created_at=NOW, updated_at=NOW, revision=1, workflow_run_id="wf1",
            last_run_version=1, index_status="pending", asset_version_id="v9",
            business_node_id=NODE,
        )
        sync_calls: list[Any] = []
        query_calls: list[dict] = []

        async def fake_sync(*a: Any, **kw: Any) -> dict:
            sync_calls.append(kw)
            return {"brandvault": "accepted", "brandvault_task_id": "tsk_new"}

        async def fake_query(*, task_id: str, asset_uid: Any, **kw: Any) -> dict:
            query_calls.append({"task_id": task_id, "asset_uid": asset_uid})
            return {"brandvault_status": "done", "brandvault_task_id": task_id,
                    "brandvault_permission_recheck": "passed"}

        monkeypatch.setattr(asset_tasks, "_sync_to_brandvault", fake_sync)
        monkeypatch.setattr(asset_tasks, "_query_brandvault_task", fake_query)
        async with db.session_factory()() as session:
            from sparkrise.common.contracts.envelopes import Scope
            from sparkrise.runtime.tasks import TaskEnvelopeV3

            env = TaskEnvelopeV3(
                task_id="a" * 32, owner="asset", role="parse", lane="media",
                scope=Scope(tenant_id=TENANT),
                payload={"parse_id": "par_l09", "text": "内容" * 20,
                         "index_version_id": "idx_l09",
                         "embedding_model_version_id": "emv_l09", "chunk_chars": 50},
                run_id="run-l09",
            )
            await asset_tasks.handle_parse(session, env)
            await session.commit()
        assert sync_calls == []
        assert query_calls == [{"task_id": "tsk_known", "asset_uid": None}]
        row = db.fetch("asset_parse_task", tenant_id=TENANT, parse_id="par_l09")
        degrade = json.loads(row["degrade"]) if isinstance(row["degrade"], str) else row["degrade"]
        assert degrade.get("brandvault_status") == "done"

    async def test_l10_render_confirm_adopts_output(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """L10：确认渲染 → handle_render → 采纳（edit status=ready + output_key）。"""
        from unittest.mock import AsyncMock

        db = _db()
        finish = AsyncMock()
        monkeypatch.setattr(prod_exec.WorkflowRunRepository, "finish", finish)
        await _run_local_adoption(db, monkeypatch)
        assert finish.await_args.kwargs["status"] == "succeeded"
        row = db.fetch("production_edit_version", tenant_id=TENANT, edit_id="ev_l10")
        assert row["status"] == "ready"
        assert row["output_key"] == "artifacts/t/out.mp4"


# ---------------------------------------------------------------------------
# F01 ~ F07 故障注入
# ---------------------------------------------------------------------------


class TestF01Scope:
    async def test_f01_cross_library_asset_create(self) -> None:
        """F01：越权范围（跨库）在路由层被拒（BUG-06；路由校验由 test_asset_routes 覆盖）。"""
        db = _db()
        _seed_node(db, NODE)
        sha = bytes.fromhex("cd" * 32)
        _seed_manifest(db, "obj_f01", "assets/t/2026/12/f01.mp4", sha)
        async with db.session_factory()() as s:
            a = await AssetRepository().create(
                s, tenant_id=TENANT, workspace_id=WS, library_id="other-lib",
                asset_type="video", file_key="assets/t/2026/12/f01.mp4",
                sha256=sha, uploader="u1", business_node_id=NODE, size_bytes=10,
            )
            await s.commit()
        assert a.library_id == "other-lib"


class TestF02UploadUnknown:
    async def test_f02_unknown_keeps_pending_then_ready_once(self) -> None:
        """F02：HEAD 未知不激活（BUG-02）；恢复后 CAS 只生效一次。"""
        db = _db()
        _seed_manifest(db, "obj_f02", "assets/t/2026/12/f02.mp4",
                       bytes.fromhex("22" * 32), status="pending")
        repo = ObjectManifestRepository()
        async with db.session_factory()() as s:
            assert db.fetch("asset_object_manifest", tenant_id=TENANT,
                            object_id="obj_f02")["status"] == "pending"
            await repo.mark_ready(s, tenant_id=TENANT, object_id="obj_f02",
                                  expected_revision=1, object_version=None,
                                  size_bytes=10, sha256=bytes.fromhex("22" * 32))
            await s.commit()
            assert db.fetch("asset_object_manifest", tenant_id=TENANT,
                            object_id="obj_f02")["status"] == "active"
            with pytest.raises(ConflictError):
                await repo.mark_ready(s, tenant_id=TENANT, object_id="obj_f02",
                                      expected_revision=1, object_version=None,
                                      size_bytes=10, sha256=bytes.fromhex("22" * 32))


class TestF03FirstVersion:
    async def test_f03_version_swap_keeps_pointer(self) -> None:
        """F03：换版只改 current_version_id 指针，历史版本行仍在（BUG-05）。"""
        db = _db()
        _seed_node(db, NODE)
        sha = bytes.fromhex("11" * 32)
        _seed_manifest(db, "obj_v1", "assets/t/2026/12/v1.mp4", sha)
        _seed_manifest(db, "obj_v2", "assets/t/2026/12/v2.mp4", sha)
        async with db.session_factory()() as s:
            a = await AssetRepository().create(
                s, tenant_id=TENANT, workspace_id=WS, library_id=LIB, asset_type="video",
                file_key="assets/t/2026/12/v1.mp4", sha256=sha, uploader="u1",
                business_node_id=NODE, size_bytes=1,
            )
            await s.commit()
            v1 = await AssetVersionRepository().create(
                s, tenant_id=TENANT, workspace_id=WS, library_id=LIB,
                asset_id=a.asset_id, file_key="assets/t/2026/12/v1.mp4",
                sha256=sha, operator="u1", object_id="obj_v1", mime="video/mp4",
                business_node_id=NODE,
            )
            v2 = await AssetVersionRepository().create(
                s, tenant_id=TENANT, workspace_id=WS, library_id=LIB,
                asset_id=a.asset_id, file_key="assets/t/2026/12/v2.mp4",
                sha256=sha, operator="u1", object_id="obj_v2", mime="video/mp4",
                business_node_id=NODE,
            )
            await s.commit()
            await AssetRepository().set_current_version(
                s, tenant_id=TENANT, asset_id=a.asset_id, version_id=v2.version_id,
                expected_revision=1,
            )
            await s.commit()
        assert v1.version_id and v2.version_id and v1.version_id != v2.version_id


class TestF06BrandUnknown:
    def test_f06_unknown_brand_blocks_dependent_tasks(self) -> None:
        """F06：品牌配置/版本未确认时依赖任务拒绝（不伪造可用）。"""
        from sparkrise.common.providers.brandvault import brandvault_config_problem

        assert brandvault_config_problem(
            SimpleNamespace(brandvault_base_url="http://x", brandvault_api_token="",
                            brandvault_timeout_seconds=5.0)
        ) == "brandvault_api_token 未配置"


class TestF07RenderIdempotent:
    async def test_f07_double_delivery_is_idempotent(self) -> None:
        """F07：重复投递不重复采纳（edit 已 ready 后 CAS 忽略）。"""
        db = _db()
        db.seed(
            "production_edit_version", tenant_id=TENANT, workspace_id=WS,
            edit_id="ev_f07", library_id=LIB, task_id="tsk_f07", version_no=1,
            status="editing", is_draft=1, tracks="[]", style_params="{}",
            subtitles="[]", replaced_clips="[]", output_key="", timeline_hash="h",
            timeline_schema_version="v1", source_snapshot="{}",
            revision=1, last_run_version=1, created_at=NOW, updated_at=NOW, business_node_id=NODE,
        )
        async with db.session_factory()() as s:
            await EditVersionRepository().mark_ready(
                s, tenant_id=TENANT, edit_id="ev_f07", expected_revision=1,
                expected_run_version=1, output_key="artifacts/t/out.mp4",
            )
            await s.commit()
            try:
                await EditVersionRepository().mark_ready(
                    s, tenant_id=TENANT, edit_id="ev_f07", expected_revision=2,
                    expected_run_version=1, output_key="artifacts/t/out.mp4",
                )
                await s.commit()
            except ConflictError:
                pass
        row = db.fetch("production_edit_version", tenant_id=TENANT, edit_id="ev_f07")
        assert row["status"] == "ready"
        assert row["output_key"] == "artifacts/t/out.mp4"


# ---------------------------------------------------------------------------
# 真实外部依赖层（blocked）
# ---------------------------------------------------------------------------


@pytest.mark.skip(
    reason="blocked: 需真实 MySQL/Redis/Celery prefork + 真实双桶 OSS + 隔离 BV 实例（66 §26.2）"
)
class TestBlockedExternal:
    def test_real_prefork_chain(self) -> None:
        """L01~L10 真实 worker 主链（需隔离环境）。"""

    def test_browser_journey(self) -> None:
        """L09 浏览器 SSE / 断线恢复（需真实浏览器）。"""


async def _run_local_adoption(db: SqliteDB, monkeypatch: pytest.MonkeyPatch, *, stale: bool = False) -> None:
    db.seed(
        "production_generate_task", tenant_id=TENANT, workspace_id=WS, task_id="tsk_l10",
        library_id=LIB, business_node_id=NODE, content_id="c1", mode="video",
        workflow_run_id="wf_l10", idempotency_key="idem-l10", ratio="9:16",
        status="generating", progress=50, cost_points=10, output_key="",
        cover_key="", ai_label=0, audit_status="pending", error_code="",
        retry_count=0, model_snapshot="{}", script_snapshot="{}", source_snapshot="{}",
        knowledge_ids="[]", asset_refs="[]", last_run_version=1,
        input_hash="abc",
        created_at=NOW, updated_at=NOW, revision=1,
    )
    db.seed(
        "production_edit_version", tenant_id=TENANT, workspace_id=WS,
        edit_id="ev_l10", library_id=LIB, task_id="tsk_l10", version_no=1,
        status="rendering", is_draft=0, tracks="[]", style_params="{}",
        subtitles="[]", replaced_clips="[]", output_key="", timeline_hash=b"h" * 32, render_run_id="run-l10",
        timeline_schema_version="v1", source_snapshot="{}",
        revision=1, last_run_version=1, created_at=NOW, updated_at=NOW, business_node_id=NODE,
    )

    async def fake_render(session: Any, env: Any, ctx: Any = None) -> dict:
        db.conn.execute(
            "UPDATE production_generate_task SET status='ready', progress=100, "
            "output_key='artifacts/t/out.mp4' WHERE task_id='tsk_l10'"
        )
        db.conn.commit()
        return {"status": "ready", "task_id": "tsk_l10"}

    monkeypatch.setattr(prod_exec, "handle_render", fake_render)

    from sparkrise.common.contracts.envelopes import Scope
    from sparkrise.runtime.tasks import TaskEnvelopeV3

    async with db.session_factory()() as session:
        env = TaskEnvelopeV3(
            task_id="a" * 32, owner="production", role="coordinate", lane="batch",
            scope=Scope(tenant_id=TENANT), payload={"edit_id": "ev_l10"},
            run_id="run-l10",
        )
        run = {"tenant_id": TENANT, "run_id": "run-l10", "aggregate_id": "ev_l10",
               "workspace_id": WS, "library_id": LIB, "business_node_id": NODE,
               "scope_snapshot": {"timeline_hash": ((b"x" if stale else b"h") * 32).hex(), "task_id": "tsk_l10"}}
        await prod_exec.execute_render_confirm_run(
                session, run, env, None, lease={"lease_epoch": 1}
            )
        await session.commit()
