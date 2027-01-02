"""brandvault 对接测试：客户端错误分类、出片适配器、端口快照、注册、素材同步与检索回映射。

SQL 部分用 ``_sqlite_session``（表结构由 ``db/ddl-*.sql`` 转出）：列名写错会直接报错。
brandvault 用 ``httpx.MockTransport`` 模拟，按其真实契约（content-marketing-agent ``docs/openapi.json``）返回。
"""

from __future__ import annotations

import hashlib
import json
import os
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from sparkrise.common.contracts.errors import (
    DependencyUnavailableError,
    NotFoundError,
    ReasonCode,
    ValidationError,
)
from sparkrise.common.providers.brandvault import BrandvaultClient, brandvault_config_problem
from sparkrise.common.storage import InMemoryObjectStorage
from sparkrise.modules.asset.application import brandvault_sync as sync
from sparkrise.modules.production.application.tasks import (
    StepResult,
    call_production_port,
    trusted_render_snapshot,
)
from sparkrise.modules.production.infrastructure.adapters.brandvault_render import (
    BrandvaultRenderAdapter,
    build_clips,
)
from tests.unit._sqlite_session import SqliteDB

TENANT, WS, LIB = "t1", "w1", "lib1"
BRAND, PROJECT = "nod_brand", "nod_proj"
NOW = datetime(2026, 12, 21, 9, 0, tzinfo=UTC)
SHA = hashlib.sha256(b"store-video").hexdigest()
UID = "ast_" + SHA[:32]


def _settings(**kw: Any) -> Any:
    base = dict(brandvault_download_prefix="https://oss.example/approved/", brandvault_base_url="http://brandvault:8080", brandvault_api_token="tok",
                brandvault_timeout_seconds=5.0, brandvault_render_poll_seconds=0.01,
                brandvault_render_timeout_seconds=5.0, brandvault_source_url_ttl_seconds=3600)
    base.update(kw)
    return SimpleNamespace(**base)


def _client(handler) -> BrandvaultClient:
    return BrandvaultClient(_settings(), transport=httpx.MockTransport(handler))


# ---------------------------------------------------------------------------
# 客户端
# ---------------------------------------------------------------------------


class TestClient:
    def test_config_problem(self) -> None:
        assert brandvault_config_problem(_settings()) is None
        assert "base_url" in (brandvault_config_problem(_settings(brandvault_base_url="")) or "")
        assert "token" in (brandvault_config_problem(_settings(brandvault_api_token="")) or "")

    async def test_sends_bearer_and_parses(self) -> None:
        seen: dict[str, Any] = {}

        def h(req: httpx.Request) -> httpx.Response:
            seen["auth"] = req.headers.get("authorization")
            seen["body"] = json.loads(req.content)
            return httpx.Response(200, json={"hits": []})

        assert await _client(h).search({"query": "门店", "brand_id": BRAND}) == {"hits": []}
        assert seen == {"auth": "Bearer tok", "body": {"query": "门店", "brand_id": BRAND}}

    @pytest.mark.parametrize(
        ("status", "body", "exc", "reason"),
        [
            (422, {"error_code": "E5010", "message": "片段 1：素材授权不可用于出片", "retryable": False},
             ValidationError, ReasonCode.VALIDATION_FAILED),
            (400, {"error_code": "E5001", "message": "bad", "retryable": False}, ValidationError, None),
            (404, {"error_code": "E5002", "message": "素材不存在", "retryable": False}, NotFoundError, None),
            (401, {"error_code": "E5008", "message": "x", "retryable": False},
             DependencyUnavailableError, ReasonCode.POLICY_MISSING),
            (503, {"error_code": "E5006", "message": "队列不可用", "retryable": True},
             DependencyUnavailableError, ReasonCode.DEPENDENCY_TIMEOUT),
            (502, None, DependencyUnavailableError, ReasonCode.DEPENDENCY_TIMEOUT),
        ],
    )
    async def test_error_mapping(self, status, body, exc, reason) -> None:
        def h(_req: httpx.Request) -> httpx.Response:
            return httpx.Response(status, json=body) if body is not None else httpx.Response(status, text="x")

        with pytest.raises(exc) as info:
            await _client(h).submit_edit({})
        if reason is not None:
            assert info.value.data.reason == reason
        if status == 422:
            assert info.value.message == "片段 1：素材授权不可用于出片"  # 原文透传给用户

    async def test_network_error_is_retryable(self) -> None:
        def h(req: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError("refused", request=req)

        with pytest.raises(DependencyUnavailableError) as info:
            await _client(h).get_edit("edt_1")
        assert info.value.data.reason == ReasonCode.DEPENDENCY_TIMEOUT

    async def test_download_follows_storage_redirect_without_token(self, tmp_path) -> None:
        seen: list[tuple[str, str | None]] = []

        def h(req: httpx.Request) -> httpx.Response:
            seen.append((req.url.host, req.headers.get("authorization")))
            if req.url.host == "brandvault":
                return httpx.Response(307, headers={"location": "https://oss.example/approved/v.mp4?sig=1"})
            return httpx.Response(200, content=b"mp4-bytes")

        path = await _client(h).download_edit_video("edt_1")
        with open(path, "rb") as fh:
            assert fh.read() == b"mp4-bytes"
        assert seen == [("brandvault", "Bearer tok"), ("oss.example", None)]  # 令牌不带给对象存储

    async def test_health_uses_healthz_without_business_auth(self) -> None:
        """B00：健康检查走 /healthz，比对版本与各适配器字段（66 §23.2）。"""
        seen: dict[str, Any] = {}

        def h(req: httpx.Request) -> httpx.Response:
            seen["path"] = req.url.path
            return httpx.Response(200, json={"ok": True, "version": "0.1.0",
                                             "adapters": {"object_store": "oss", "scene": "demo",
                                                          "asr": "demo", "embedder": "demo"}})

        body = await _client(h).health()
        assert seen["path"] == "/healthz"
        assert body["ok"] is True and body["adapters"]["object_store"] == "oss"

    async def test_check_compliance_returns_violations_as_evidence(self) -> None:
        """B06：200 带 violations 是规则证据，不等于放行（由 SR 审核合并判定）。"""
        seen: dict[str, Any] = {}

        def h(req: httpx.Request) -> httpx.Response:
            seen["path"] = req.url.path
            seen["body"] = json.loads(req.content)
            return httpx.Response(200, json={"compliance_score": 0,
                                             "violations": [{"code": "demo", "severity": "blocker",
                                                             "message": "示例禁词"}]})

        body = await _client(h).check_compliance({"brand_id": BRAND, "text": "绝对有效"})
        assert seen["path"] == "/ai/compliance/check"
        assert body["violations"][0]["severity"] == "blocker"

    async def test_fetch_subtitles_returns_path_or_none_on_404(self) -> None:
        """B10：有字幕取 srt；404 表示无字幕，返回 None 而非抛错。"""

        def h(req: httpx.Request) -> httpx.Response:
            if req.url.path == "/ai/edits/edt_1/subtitles":
                return httpx.Response(200, content=b"1\\n00:00:00,000 --> 00:00:01,000\\nhi\\n")
            return httpx.Response(404, json={"error_code": "E5002", "message": "无字幕", "retryable": False})

        path = await _client(h).download_edit_subtitles("edt_1")
        assert path and open(path, "rb").read().startswith(b"1")
        os.unlink(path)
        assert await _client(h).download_edit_subtitles("edt_2") is None

    async def test_batch_submit_and_get(self) -> None:
        """B11/B12：批次提交与查询。"""
        seen: list[str] = []

        def h(req: httpx.Request) -> httpx.Response:
            seen.append(f"{req.method} {req.url.path}")
            return httpx.Response(202 if req.method == "POST" else 200,
                                  json={"batch_id": "batch_1", "variants": []})

        assert (await _client(h).submit_batch({"brand_id": BRAND, "slots": []}))["batch_id"] == "batch_1"
        assert (await _client(h).get_batch("batch_1"))["batch_id"] == "batch_1"
        assert seen == ["POST /ai/edit-batches", "GET /ai/edit-batches/batch_1"]

    @pytest.mark.parametrize("bad", ["../x", "a/b", "a?x=1", "a%2fb", "..", "a\\nb", "a\x00b"])
    async def test_rejects_unsafe_id_segment(self, bad: str) -> None:
        """66 §23.3：路径段 ID 只允许预期单段，拒绝斜线/点段/编码分隔符。"""
        with pytest.raises(ValidationError):
            await _client(lambda r: httpx.Response(200, json={})).get_edit(bad)

    async def test_rejects_non_https_redirect(self) -> None:
        """66 §23.3：307 目标必须是 HTTPS；http 主机拒绝。"""

        def h(req: httpx.Request) -> httpx.Response:
            return httpx.Response(307, headers={"location": "http://oss.example/v.mp4"})

        with pytest.raises(ValidationError):
            await _client(h).download_edit_video("edt_1")


# ---------------------------------------------------------------------------
# 出片适配器
# ---------------------------------------------------------------------------


class FakeBrandvault:
    """按 brandvault 契约回应：素材归属、受理剪辑、轮询、下载。"""

    def __init__(self, *, final: dict[str, Any] | None = None, polls_before_done: int = 1) -> None:
        self.final = final or {"status": "done"}
        self.polls_left = polls_before_done
        self.submitted: list[dict[str, Any]] = []

    def __call__(self, req: httpx.Request) -> httpx.Response:
        path = req.url.path
        if path.startswith("/ai/assets/"):
            return httpx.Response(200, json={"asset_uid": path.rsplit("/", 1)[1], "brand_id": BRAND})
        if path == "/ai/edits":
            self.submitted.append(json.loads(req.content))
            return httpx.Response(202, json={"edit_id": "edt_1", "status": "queued", "deduplicated": False,
                                             "duration_sec": 6.0, "timeline": []})
        if path == "/ai/edits/edt_1":
            if self.polls_left > 0:
                self.polls_left -= 1
                return httpx.Response(200, json={"edit_id": "edt_1", "status": "rendering", "progress": 40})
            return httpx.Response(200, json={
                "edit_id": "edt_1", "progress": 100, **self.final,
                "timeline": [{"index": 0, "asset_uid": UID, "chunk_id": "chk_1", "kind": "video",
                              "source_start": 1.0, "source_end": 4.0, "out_start": 0.0, "out_end": 3.0,
                              "caption": "清晨的门店", "matched_by": "query", "license_id": "lic_1"},
                             {"index": 1, "asset_uid": UID, "chunk_id": "chk_2", "kind": "video",
                              "source_start": 4.0, "source_end": 8.0, "out_start": 3.0, "out_end": 7.0,
                              "caption": "现磨现做", "matched_by": "query", "license_id": "lic_1"}],
                "manifest": {"manifest_version": 1, "sources": [{"asset_uid": UID, "sha256": SHA}]},
            })
        if path == "/ai/edits/edt_1/video":
            return httpx.Response(200, content=b"\x00\x00\x00 ftypisom-fake-mp4")
        if path == "/ai/edits/edt_1/subtitles":
            # B10：要求字幕（时间轴有 caption）时，字幕文件应可取
            return httpx.Response(200, content="1\n00:00:00,000 --> 00:00:03,000\n清晨的门店\n".encode())
        return httpx.Response(404, json={"error_code": "E5002", "message": "no", "retryable": False})


def _adapter(fake: FakeBrandvault, storage: InMemoryObjectStorage, **kw: Any) -> BrandvaultRenderAdapter:
    async def no_sleep(_s: float) -> None:
        return None

    return BrandvaultRenderAdapter(_settings(**kw), client=BrandvaultClient(_settings(**kw),
                                   transport=httpx.MockTransport(fake)), storage=storage, sleep=no_sleep)


BOARD = {"storyboard": [
    {"画面": "清晨门店外景", "口播": "清晨的门店", "时长": 3},
    {"visual": "咖啡拉花特写", "voiceover": "现磨现做", "duration": 4}]}


def _snapshot(**trusted: Any) -> dict[str, Any]:
    """任务层 ``trusted_render_snapshot`` 的产物形状：客户端展示参数 + 服务端 ``_trusted``。"""
    t = {"cost_points": 30, "brand_id": BRAND, "asset_uids": [UID], "script_snapshot": BOARD}
    t.update(trusted)
    return {"ratio": "16:9", "target_duration": 15, "_trusted": t}


class TestRenderAdapter:
    async def test_happy_path_outputs_valid_step_result(self) -> None:
        fake, storage = FakeBrandvault(), InMemoryObjectStorage()
        out = await _adapter(fake, storage)(task_id="gtk_1", tenant_id=TENANT, stage="render",
                                            source_snapshot=_snapshot())
        step = StepResult.model_validate(out)  # 与任务层的出口契约一致（extra=forbid）
        assert step.progress == 100 and step.settle is not None
        assert step.settle.actual_points == 30
        assert step.settle.billing_command_id == "render:gtk_1"
        assert step.settle.ai_label is True
        assert step.settle.output_key == "artifacts/t1/production/render/gtk_1/video.mp4"
        assert storage.contents[("artifact", step.settle.output_key)].startswith(b"\x00\x00\x00 ftyp")
        manifest = json.loads(storage.contents[("artifact", "artifacts/t1/production/render/gtk_1/manifest.json")])
        assert manifest["sources"][0]["sha256"] == SHA
        assert step.shots and step.shots[0]["asset_uid"] == UID  # 供结算前复核
        body = fake.submitted[0]
        assert body["request_id"] == "sr-render-gtk_1"  # 重投 = 同一剪辑任务
        assert body["brand_id"] == BRAND and body["resolution"] == "1920x1080"
        assert [c["query"] for c in body["clips"]] == ["清晨门店外景", "咖啡拉花特写"]
        assert [c["caption"] for c in body["clips"]] == ["清晨的门店", "现磨现做"]
        assert [c["duration_sec"] for c in body["clips"]] == [3.0, 4.0]

    async def test_refuses_without_server_resolved_inputs(self) -> None:
        """审查阻断项：客户端快照里的品牌 / 点数不能被采信。"""
        fake = FakeBrandvault()
        for snap in ({"ratio": "9:16", "brandvault_brand_id": "nod_other", "actual_points": 0},
                     {"_trusted": {"cost_points": 30}}):
            with pytest.raises(DependencyUnavailableError):
                await _adapter(fake, InMemoryObjectStorage())(task_id="gtk_1", tenant_id=TENANT, stage="render",
                                                              source_snapshot=snap)
        assert fake.submitted == []

    async def test_zero_cost_refused_when_points_enabled(self, monkeypatch) -> None:
        """点数功能启用时 0 点任务不能出片结算；关闭时（默认）按 0 点放行。"""
        from types import SimpleNamespace

        from sparkrise.modules.production.infrastructure.adapters import brandvault_render as br

        monkeypatch.setattr(br, "_points_billing_disabled", lambda: False)
        fake = FakeBrandvault()
        with pytest.raises(ValidationError):
            await _adapter(fake, InMemoryObjectStorage())(task_id="gtk_1", tenant_id=TENANT, stage="render",
                                                          source_snapshot=_snapshot(cost_points=0))
        assert fake.submitted == []

    async def test_zero_cost_allowed_when_points_disabled(self, monkeypatch) -> None:
        """点数功能关闭（默认）：0 点出片可提交，结算 actual_points=0。"""
        from sparkrise.modules.production.infrastructure.adapters import brandvault_render as br

        monkeypatch.setattr(br, "_points_billing_disabled", lambda: True)
        fake = FakeBrandvault()
        out = await _adapter(fake, InMemoryObjectStorage())(task_id="gtk_1", tenant_id=TENANT, stage="render",
                                                           source_snapshot=_snapshot(cost_points=0))
        assert out["settle"]["actual_points"] == 0
        assert fake.submitted

    async def test_non_retryable_failure_is_validation(self) -> None:
        fake = FakeBrandvault(final={"status": "failed", "retryable": False,
                                     "error_message": "素材 ast_x 授权已不可用于出片（LICENSE_EXPIRED_OR_SCOPE）"})
        with pytest.raises(ValidationError) as info:
            await _adapter(fake, InMemoryObjectStorage())(task_id="gtk_1", tenant_id=TENANT, stage="render",
                                                          source_snapshot=_snapshot())
        assert "LICENSE_EXPIRED_OR_SCOPE" in info.value.message

    async def test_retryable_failure_and_timeout_are_dependency_errors(self) -> None:
        fake = FakeBrandvault(final={"status": "failed", "retryable": True, "error_message": "超时"})
        with pytest.raises(DependencyUnavailableError):
            await _adapter(fake, InMemoryObjectStorage())(task_id="gtk_1", tenant_id=TENANT, stage="render",
                                                          source_snapshot=_snapshot())
        slow = FakeBrandvault(polls_before_done=10**6)
        ticks = iter(range(10**6))
        adapter = _adapter(slow, InMemoryObjectStorage(), brandvault_render_timeout_seconds=3.0)
        adapter._clock = lambda: float(next(ticks))
        with pytest.raises(DependencyUnavailableError) as info:
            await adapter(task_id="gtk_1", tenant_id=TENANT, stage="render", source_snapshot=_snapshot())
        assert "可重试" in info.value.message


class FakeMedia:
    """RenderMediaPort 替身：记录调用，按设定返回。"""

    def __init__(self, *, bad: list[str] | None = None) -> None:
        self.resolved: list[dict] = []
        self.checked: list[list[str]] = []
        self.bad = bad or []

    async def resolve(self, **kw: Any) -> dict[str, Any]:
        self.resolved.append(kw)
        return {"brand_id": BRAND, "asset_uids": [UID]}

    async def unusable(self, *, tenant_id: str, asset_uids: list[str]) -> list[str]:
        self.checked.append(asset_uids)
        return [u for u in asset_uids if u in self.bad]


def _ctx(media: FakeMedia | None) -> Any:
    return SimpleNamespace(ports=SimpleNamespace(render_media=media), engine=None)


TASK = {"source_snapshot": json.dumps({"ratio": "9:16", "actual_points": 0, "quoted_points": 1,
                                       "brandvault_brand_id": "nod_OTHER_TENANT",
                                       "asset_refs": [{"asset_id": "a_evil", "sha256_hex": "f" * 64}]}),
        "cost_points": 25, "asset_refs": json.dumps([{"asset_id": "a1", "sha256_hex": "f" * 64}]),
        "script_snapshot": json.dumps(BOARD), "library_id": LIB, "business_node_id": PROJECT}


class TestTrustedSnapshot:
    async def test_billing_brand_and_assets_come_from_server(self) -> None:
        """审查阻断项 1、2：客户端 actual_points=0 / 别家品牌 ID / 任意 sha256 都不生效。"""
        media = FakeMedia()
        snap = await trusted_render_snapshot(TASK, _ctx(media), tenant_id=TENANT)
        assert snap["_trusted"] == {"cost_points": 25, "brand_id": BRAND, "asset_uids": [UID],
                                    "script_snapshot": BOARD}
        for key in ("actual_points", "quoted_points", "brandvault_brand_id", "asset_refs"):
            assert key not in snap
        assert snap["ratio"] == "9:16"
        assert media.resolved == [{"tenant_id": TENANT, "library_id": LIB, "business_node_id": PROJECT,
                                   "asset_ids": ["a1"]}]  # 任务行的 asset_id，不是快照里的

    async def test_fails_closed_without_port(self) -> None:
        with pytest.raises(DependencyUnavailableError):
            await trusted_render_snapshot(TASK, _ctx(None), tenant_id=TENANT)

    async def test_plain_ports_get_raw_snapshot_unchanged(self) -> None:
        """审查应修项 5：ffmpeg / LLM 端口的输入与接入前完全一致。"""
        seen: dict[str, Any] = {}

        async def plain_port(**kw: Any) -> dict[str, Any]:
            seen.update(kw)
            return {"progress": 100}

        out = await call_production_port(plain_port, task=TASK, ctx=None, task_id="gtk_1", tenant_id=TENANT,
                                         stage="generation", payload={"x": 1})
        assert out == {"progress": 100}
        assert seen["source_snapshot"] == TASK["source_snapshot"]

    async def test_render_sources_rechecked_before_settle(self) -> None:
        fake, media = FakeBrandvault(), FakeMedia()
        adapter = _adapter(fake, InMemoryObjectStorage())
        out = await call_production_port(adapter, task=TASK, ctx=_ctx(media), task_id="gtk_1", tenant_id=TENANT,
                                         stage="render", payload=None)
        assert media.checked == [[UID]]
        assert out["shots"] is None  # 不覆盖生成阶段的分镜对象
        assert out["settle"]["actual_points"] == 25
        with pytest.raises(ValidationError) as info:
            await call_production_port(_adapter(FakeBrandvault(), InMemoryObjectStorage()), task=TASK,
                                       ctx=_ctx(FakeMedia(bad=[UID])), task_id="gtk_2", tenant_id=TENANT,
                                       stage="render", payload=None)
        assert "拒绝结算" in info.value.message


class TestBuildClips:
    def test_assets_split_evenly_without_storyboard(self) -> None:
        clips = build_clips({"target_duration": 12, "script_snapshot": {}}, ["ast_a", "ast_b", "ast_c"])
        assert clips == [{"asset_uid": u, "duration_sec": 4.0, "caption": ""} for u in ("ast_a", "ast_b", "ast_c")]

    def test_total_capped_to_180_seconds(self) -> None:
        board = [{"visual": f"镜头{i}", "duration": 60} for i in range(6)]
        clips = build_clips({"script_snapshot": {"storyboard": board}}, [])
        assert sum(c["duration_sec"] for c in clips) <= 180.0 + 1e-6

    def test_nothing_to_cut_is_rejected(self) -> None:
        with pytest.raises(ValidationError):
            build_clips({"script_snapshot": {}}, [])


class TestRegistry:
    def test_brandvault_replaces_ffmpeg_for_render(self, monkeypatch: pytest.MonkeyPatch) -> None:
        from sparkrise.app import provider_registry
        from sparkrise.common import external_ports as ports
        from sparkrise.common.config.settings import Settings
        from sparkrise.modules.production.infrastructure.adapters.brandvault_render import (
            BrandvaultRenderAdapter as Adapter,
        )

        ports.reset_ports()
        settings = Settings(release_id="t", db_user="u", db_password="p", redis_cache_password="p",
                            redis_work_password="p", brandvault_base_url="http://brandvault:8080",
                            brandvault_api_token="tok")
        provider_registry.register_media_ports(settings)
        assert isinstance(ports.get_port(ports.CAP_PRODUCTION_RENDER), Adapter)
        ports.reset_ports()
        plain = Settings(release_id="t", db_user="u", db_password="p", redis_cache_password="p",
                         redis_work_password="p")
        provider_registry.register_media_ports(plain)
        assert not isinstance(ports.get_port(ports.CAP_PRODUCTION_RENDER), Adapter)
        ports.reset_ports()


# ---------------------------------------------------------------------------
# 素材同步 + 检索回映射（真 SQL）
# ---------------------------------------------------------------------------

TABLES = ("asset_asset", "asset_asset_version", "asset_object_manifest", "asset_asset_license",
          "asset_bv_brand_binding", "asset_brand_profile", "asset_business_node", "asset_business_node_closure")


def _fill(db: SqliteDB, table: str, **values: Any) -> None:
    """按 DDL 把 NOT NULL 且无默认值的列补上占位值，只关心测试相关的列。"""
    for _cid, name, ctype, notnull, default, _pk in db.conn.execute(f'PRAGMA table_info("{table}")').fetchall():
        if name in values or not notnull or default is not None:
            continue
        values[name] = 0 if ctype in ("INTEGER", "NUMERIC") else (b"\x00" * 32 if ctype == "BLOB" else (
            "[]" if ctype == "TEXT" and name in ("tags", "ai_tags", "channels", "angles_3d", "project_tags",
                                                 "tone_tags", "brand_colors", "logo_rules", "auth_channels",
                                                 "license_snapshot", "attributes") else "x"))
    db.seed(table, **values)


def _node(db: SqliteDB, node: str, parent: str | None) -> None:
    _fill(db, "asset_business_node", tenant_id=TENANT, workspace_id=WS, library_id=LIB, node_id=node,
          parent_node_id=parent, node_type_code="brand" if parent is None else "project",
          display_name="拾光咖啡" if parent is None else "门店项目", status="active", deleted_at=None,
          created_at=NOW, updated_at=NOW)


@pytest.fixture()
def seeded() -> Any:
    db = SqliteDB(TABLES)
    _node(db, BRAND, None)
    _node(db, PROJECT, BRAND)
    for anc, desc, depth in ((BRAND, BRAND, 0), (PROJECT, PROJECT, 0), (BRAND, PROJECT, 1)):
        _fill(db, "asset_business_node_closure", tenant_id=TENANT, workspace_id=WS, library_id=LIB,
              ancestor_node_id=anc, descendant_node_id=desc, depth=depth, created_at=NOW)
    _fill(db, "asset_brand_profile", revision=1, tenant_id=TENANT, workspace_id=WS, library_id=LIB, brand_id=BRAND,
          banned_words=json.dumps({"zh": ["最"], "en": ["best"]}), brand_colors=json.dumps(["#6C4CF6", "bad"]),
          tone_tags=json.dumps(["温暖"]), target_audience="白领", slogan="慢一点", deleted_at=None,
          created_at=NOW, updated_at=NOW)
    profile = db.fetch("asset_brand_profile", brand_id=BRAND)
    _fill(db, "asset_bv_brand_binding", binding_id="id", tenant_id=TENANT, workspace_id=WS,
          library_id=LIB, business_node_id=BRAND, namespace_id="ns", config_version_id="cfg",
          brand_id=BRAND, bv_brand_id=BRAND, desired_revision=1, confirmed_revision=1,
          snapshot_hash=sync.snapshot_digest({**profile, "display_name": "拾光咖啡"}), status="synced")
    _fill(db, "asset_object_manifest", object_id="obj_1", tenant_id=TENANT, workspace_id=WS, library_id=LIB,
          bucket_alias="asset", object_key="assets/t1/2026/12/abc.mp4", status="active", created_at=NOW,
          owner_service="asset", purpose="asset", sha256=bytes.fromhex(SHA), business_node_id=PROJECT,
          updated_at=NOW)
    _fill(db, "asset_asset", tenant_id=TENANT, workspace_id=WS, asset_id="a1", library_id=LIB, asset_type="video",
          file_key="assets/t1/2026/12/abc.mp4", sha256=bytes.fromhex(SHA), tags=json.dumps(["门店"]),
          deleted_at=None, business_node_id=PROJECT, rights_status="unknown", uploader="u", created_at=NOW,
          updated_at=NOW, current_version_id="v1", commercial=1, channels=json.dumps([]))
    _fill(db, "asset_asset_version", tenant_id=TENANT, workspace_id=WS, library_id=LIB, version_id="v1",
          asset_id="a1", version_no=1, file_key="assets/t1/2026/12/abc.mp4", sha256=bytes.fromhex(SHA),
          object_id="obj_1", mime="video/mp4", business_node_id=PROJECT, created_at=NOW, updated_at=NOW)
    _fill(db, "asset_asset_license", license_id="lic_1", tenant_id=TENANT, workspace_id=WS, asset_version_id="v1",
          license_version=1, commercial=1, valid_from=None, valid_until=datetime(2027, 12, 31, tzinfo=UTC),
          channels=json.dumps(["douyin"]), rights_holder="拾光", status="valid", created_at=NOW, updated_at=NOW)
    try:
        yield db
    finally:
        db.close()


class RecordingClient:
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict]] = []

    async def upsert_brand(self, body: dict) -> dict:
        self.calls.append(("brand", body))
        return body

    async def ingest(self, body: dict) -> dict:
        self.calls.append(("ingest", body))
        return {"task_id": "tsk_1", "asset_uid": UID, "status": "queued"}


class TestAssetSync:
    async def test_sync_uses_confirmed_brand_then_ingest_with_internal_url_and_license(self, seeded: SqliteDB) -> None:
        client, storage = RecordingClient(), InMemoryObjectStorage()
        async with seeded.session_factory()() as session:
            out = await sync.sync_version(session, namespace="ns", config="cfg", client=client, storage=storage, tenant_id=TENANT,
                                          asset_version_id="v1", ttl_seconds=3600)
        assert out == {"brandvault": "accepted", "brandvault_task_id": "tsk_1", "brandvault_asset_uid": UID,
                       "brandvault_licensed": True, "brandvault_namespace": "ns",
                       "brandvault_config": "cfg", "brandvault_binding": "id", "brandvault_revision": 1}
        [(kind, ingest)] = client.calls
        assert kind == "ingest"
        assert ingest["brand_id"] == BRAND and ingest["sha256"] == SHA
        assert ingest["object_key"] == "sr/t1/a1/v1.mp4"
        assert ingest["source_url"].startswith("memory-internal://asset/")  # 内网端点签名，不是浏览器那份
        assert ingest["license"] == {"license_id": "lic_1", "scope": "commercial", "channels": ["douyin"],
                                     "valid_until": "2027-12-31"}
        assert ingest["tags_manual"] == ["门店"]

    async def _ingested(self, db: SqliteDB) -> dict:
        client = RecordingClient()
        async with db.session_factory()() as session:
            await sync.sync_version(session, namespace="ns", config="cfg", client=client, storage=InMemoryObjectStorage(),
                                    tenant_id=TENANT, asset_version_id="v1", ttl_seconds=3600)
        return client.calls[0][1] if client.calls else {}

    async def test_manifest_mismatch_prevents_ingest(self, seeded: SqliteDB) -> None:
        seeded.conn.execute("UPDATE asset_object_manifest SET object_key='wrong'")
        assert await self._ingested(seeded) == {}

    async def test_outdated_confirmation_prevents_ingest(self, seeded: SqliteDB) -> None:
        seeded.conn.execute("UPDATE asset_brand_profile SET revision=2")
        assert await self._ingested(seeded) == {}

    async def test_license_status_variants(self, seeded: SqliteDB) -> None:
        """审查项 4：LICENSE_OK 只认 valid（active 已退正典，读取侧不再宽容）。"""
        seeded.conn.execute("UPDATE asset_asset_license SET status = 'valid'")
        assert (await self._ingested(seeded))["license"]["license_id"] == "lic_1"
        seeded.conn.execute("UPDATE asset_asset_license SET status = 'revoked'")
        seeded.conn.execute("UPDATE asset_asset SET rights_status = 'valid'")
        # 有许可行但已撤销：就是不可用，不回落到主档的「已确认」
        assert await self._ingested(seeded) == {}

    async def test_falls_back_to_asset_rights_when_no_license_row(self, seeded: SqliteDB) -> None:
        seeded.conn.execute("DELETE FROM asset_asset_license")
        assert await self._ingested(seeded) == {}  # rights_status=pending
        seeded.conn.execute("UPDATE asset_asset SET rights_status = 'valid', channels = '[\"xhs\"]', "
                            "auth_expire = '2027-06-30T00:00:00'")
        assert (await self._ingested(seeded))["license"] == {
            "license_id": "asset-rights-a1", "scope": "commercial", "channels": ["xhs"], "valid_until": "2027-06-30"}

    async def test_asset_outside_any_brand_is_skipped(self, seeded: SqliteDB) -> None:
        seeded.conn.execute("DELETE FROM asset_brand_profile")
        client = RecordingClient()
        async with seeded.session_factory()() as session:
            out = await sync.sync_version(session, namespace="ns", config="cfg", client=client, storage=InMemoryObjectStorage(),
                                          tenant_id=TENANT, asset_version_id="v1", ttl_seconds=3600)
        assert out == {"brandvault": "skipped:no_brand_profile"} and client.calls == []

    async def test_hits_map_back_only_within_brand_subtree_and_live_assets(self, seeded: SqliteDB) -> None:
        async with seeded.session_factory()() as session:
            got = await sync.map_hits_to_versions(session, tenant_id=TENANT, library_id=LIB, brand_id=BRAND,
                                                  asset_uids=[UID, "ast_" + "0" * 32, "junk"])
            assert got == {UID: [{"version_id": "v1", "asset_id": "a1"}]}
            other_tenant = await sync.map_hits_to_versions(session, tenant_id="t2", library_id=LIB,
                                                           brand_id=BRAND, asset_uids=[UID])
            assert other_tenant == {}
            seeded.conn.execute("UPDATE asset_asset SET deleted_at = '2026-12-21T00:00:00'")
            assert await sync.map_hits_to_versions(session, tenant_id=TENANT, library_id=LIB, brand_id=BRAND,
                                                   asset_uids=[UID]) == {}


class TestRenderMedia:
    async def test_resolve_from_server_side_records(self, seeded: SqliteDB) -> None:
        async with seeded.session_factory()() as session:
            got = await sync.resolve_render_media(session, tenant_id=TENANT, library_id=LIB,
                                                  business_node_id=PROJECT, asset_ids=["a1"])
            assert got == {"brand_id": BRAND, "asset_uids": [UID]}
            # 没选素材：取任务节点最近的品牌祖先
            got = await sync.resolve_render_media(session, tenant_id=TENANT, library_id=LIB,
                                                  business_node_id=PROJECT, asset_ids=[])
            assert got == {"brand_id": BRAND, "asset_uids": []}
            # 别的租户拿同一个 asset_id 来出片：查不到
            with pytest.raises(ValidationError):
                await sync.resolve_render_media(session, tenant_id="t2", library_id=LIB,
                                                business_node_id=PROJECT, asset_ids=["a1"])

    async def test_mixed_brands_rejected(self, seeded: SqliteDB) -> None:
        _node(seeded, "nod_b2", None)
        _fill(seeded, "asset_business_node_closure", tenant_id=TENANT, workspace_id=WS, library_id=LIB,
              ancestor_node_id="nod_b2", descendant_node_id="nod_b2", depth=0, created_at=NOW)
        _fill(seeded, "asset_brand_profile", tenant_id=TENANT, workspace_id=WS, library_id=LIB, brand_id="nod_b2",
              banned_words="[]", deleted_at=None, created_at=NOW, updated_at=NOW)
        other = hashlib.sha256(b"other").digest()
        _fill(seeded, "asset_asset", tenant_id=TENANT, workspace_id=WS, asset_id="a2", library_id=LIB,
              asset_type="video", file_key="k2", sha256=other, deleted_at=None, business_node_id="nod_b2",
              rights_status="unknown", uploader="u", created_at=NOW, updated_at=NOW, current_version_id="v2")
        _fill(seeded, "asset_asset_version", tenant_id=TENANT, workspace_id=WS, library_id=LIB, version_id="v2",
              asset_id="a2", version_no=1, file_key="k2", sha256=other, object_id="obj_1", mime="video/mp4",
              business_node_id="nod_b2", created_at=NOW, updated_at=NOW)
        async with seeded.session_factory()() as session:
            with pytest.raises(ValidationError) as info:
                await sync.resolve_render_media(session, tenant_id=TENANT, library_id=LIB,
                                                business_node_id=PROJECT, asset_ids=["a1", "a2"])
        assert "不同品牌" in info.value.message

    async def test_unusable_recheck_follows_current_rights(self, seeded: SqliteDB) -> None:
        async with seeded.session_factory()() as session:
            check = lambda: sync.unusable_timeline_assets(  # noqa: E731
                session, tenant_id=TENANT, asset_uids=[UID], today="2026-12-21")
            assert await check() == []
            seeded.conn.execute("UPDATE asset_asset_license SET status = 'revoked'")
            assert await check() == [UID]
            seeded.conn.execute("UPDATE asset_asset_license SET status = 'valid', "
                                "valid_until = '2026-12-01T00:00:00'")
            assert await check() == [UID]  # 已过期
            seeded.conn.execute("UPDATE asset_asset_license SET valid_until = NULL, commercial = 0")
            assert await check() == [UID]  # 非商用
            seeded.conn.execute("UPDATE asset_asset_license SET commercial = 1")
            assert await check() == []
            seeded.conn.execute("UPDATE asset_asset SET deleted_at = '2026-12-21T00:00:00'")
            assert await check() == [UID]


class TestSearchRoute:
    @pytest.fixture()
    def route(self, seeded: SqliteDB, monkeypatch: pytest.MonkeyPatch) -> Any:
        from sparkrise.modules.asset.api.routes import ai_paths

        monkeypatch.setattr(ai_paths, "session_scope", lambda _e: seeded.session_factory()())
        actor = SimpleNamespace(actor_id="acc_1", capabilities=("asset_manage",),
                                scope=SimpleNamespace(tenant_id=TENANT, workspace_id=WS, library_id=LIB))
        request = SimpleNamespace(state=SimpleNamespace(auth=SimpleNamespace(actor=actor, session=None)),
                                  app=SimpleNamespace(state=SimpleNamespace(sr=SimpleNamespace(engine=object()))),
                                  headers={})
        return ai_paths, request

    async def test_hits_carry_time_coordinates_and_unmapped_dropped(self, route: Any) -> None:
        ai_paths, request = route
        sent: dict[str, Any] = {}

        def h(req: httpx.Request) -> httpx.Response:
            sent.update(json.loads(req.content))
            return httpx.Response(200, json={"hits": [
                {"chunk_id": "chk_1", "asset_uid": UID, "score": 0.03, "dense_rank": 1, "bm25_rank": 2,
                 "text": "清晨开门", "kind": "shot", "start_ts": 12.4, "end_ts": 15.9, "tags": []},
                {"chunk_id": "chk_x", "asset_uid": "ast_" + "f" * 32, "score": 0.02, "dense_rank": 2,
                 "bm25_rank": None, "text": "", "kind": "shot", "start_ts": 0, "end_ts": 1, "tags": []}]})

        # 传项目节点也可以：按最近的品牌祖先检索
        body = ai_paths.SearchRequest(query="门店", brand_id=PROJECT, limit=10, asset_type="video")
        res = await ai_paths._search_via_brandvault(body, request, ai_paths.current_scope(request), _client(h))
        assert sent == {"query": "门店", "top_k": 10, "kind": "shot", "brand_id": BRAND}
        assert [i.model_dump() for i in res.items] == [{
            "asset_id": "a1", "asset_version_id": "v1", "score": 0.03, "matched_by": "dense+bm25",
            "chunk_id": "chk_1", "kind": "shot", "start_ts": 12.4, "end_ts": 15.9, "text": "清晨开门"}]

    async def test_guards(self, route: Any) -> None:
        ai_paths, request = route
        scope = ai_paths.current_scope(request)

        def never(_req: httpx.Request) -> httpx.Response:
            raise AssertionError("不应调用 brandvault")

        for body, exc in (
            (ai_paths.SearchRequest(query="门店"), ValidationError),  # 不给品牌 = 跨品牌检索，拒绝
            (ai_paths.SearchRequest(query="门店", brand_id="nod_other_tenant"), NotFoundError),
            # 标签/日期过滤已支持（B05）；不支持的素材类型仍显式拒绝
            (ai_paths.SearchRequest(query="门店", brand_id=BRAND, asset_type="bogus"), ValidationError),
            (ai_paths.SearchRequest(image_object_key="k", brand_id=BRAND), DependencyUnavailableError),
        ):
            with pytest.raises(exc):
                await ai_paths._search_via_brandvault(body, request, scope, _client(never))

    async def test_unconfigured_still_503(self, route: Any, monkeypatch: pytest.MonkeyPatch) -> None:
        ai_paths, request = route
        from sparkrise.common.config import settings as settings_mod

        monkeypatch.setattr(settings_mod, "get_settings", lambda: _settings(brandvault_base_url=""))
        with pytest.raises(DependencyUnavailableError):
            await ai_paths.search_assets(ai_paths.SearchRequest(query="门店", brand_id=BRAND), request)


@pytest.mark.parametrize("case", ["complete", "skipped", "wrong_domain", "partial", "warning", "repeat_chunk", "revoked"])
async def test_ingest_receipt_must_match_current_evidence(case, seeded, monkeypatch):
    from unittest.mock import AsyncMock
    from sparkrise.modules.asset.application import tasks

    settings = _settings(brandvault_namespace_id="ns", brandvault_config_version_id="cfg")
    monkeypatch.setattr("sparkrise.common.config.settings.get_settings", lambda: settings)
    stages = ["probe", "chunk", "transcribe", "tag", "embed", "compliance", "index"]
    if case == "partial":
        stages.pop()

    def _stage_status(name: str) -> str:
        return "skipped" if (case == "skipped" and name == "transcribe") else "done"

    client = RecordingClient()
    client.get_task = AsyncMock(return_value={
        "task_id": "tsk_1", "status": "done", "asset_uid": UID,
        "stages": [{"name": name, "status": _stage_status(name)} for name in stages],
        "warnings": ["partial"] if case == "warning" else [],
    })
    monkeypatch.setattr("sparkrise.common.providers.brandvault.BrandvaultClient", lambda _: client)
    async with seeded.session_factory()() as session:
        receipt = await sync.sync_version(
            session, namespace="ns", config="cfg", client=client, storage=InMemoryObjectStorage(),
            tenant_id=TENANT, asset_version_id="v1", ttl_seconds=3600,
        )
        client.get_asset = AsyncMock(return_value={
            "asset_uid": UID, "status": "ready", "brand_id": BRAND, "sha256": SHA,
            "license": client.calls[0][1]["license"],
            "chunks": [{"chunk_id": "one"}] * (2 if case == "repeat_chunk" else 1),
        })
        if case == "wrong_domain":
            receipt["brandvault_namespace"] = "other"
        if case == "revoked":
            seeded.conn.execute("UPDATE asset_asset_license SET status='revoked'")
        result = await tasks._query_brandvault_task(
            task_id="tsk_1", asset_uid=UID, session=session, tenant_id=TENANT,
            asset_version_id="v1", receipt=receipt,
        )
    assert bool(result.get("brandvault_adopted")) == (case in {"complete", "skipped"})
    if case == "wrong_domain":
        client.get_task.assert_not_awaited()
    if case in {"wrong_domain", "partial", "warning", "revoked"}:
        client.get_asset.assert_not_awaited()


async def test_permission_recheck_uses_asset_rights_fallback(seeded, monkeypatch):
    """W3 权限复查：无独立许可行时，靠素材主档 rights_status 回退仍应采纳（回归 asset_id 漏选）。"""
    from unittest.mock import AsyncMock

    from sparkrise.modules.asset.application import tasks

    settings = _settings(brandvault_namespace_id="ns", brandvault_config_version_id="cfg")
    monkeypatch.setattr("sparkrise.common.config.settings.get_settings", lambda: settings)
    seeded.conn.execute("DELETE FROM asset_asset_license")
    seeded.conn.execute("UPDATE asset_asset SET rights_status='valid'")
    client = RecordingClient()
    client.get_task = AsyncMock(return_value={
        "task_id": "tsk_1", "status": "done", "asset_uid": UID,
        "stages": [{"name": name, "status": "done"} for name in
                   ["probe", "chunk", "transcribe", "tag", "embed", "compliance", "index"]],
        "warnings": [],
    })
    monkeypatch.setattr("sparkrise.common.providers.brandvault.BrandvaultClient", lambda _: client)
    async with seeded.session_factory()() as session:
        receipt = await sync.sync_version(
            session, namespace="ns", config="cfg", client=client, storage=InMemoryObjectStorage(),
            tenant_id=TENANT, asset_version_id="v1", ttl_seconds=3600,
        )
        client.get_asset = AsyncMock(return_value={
            "asset_uid": UID, "status": "ready", "brand_id": BRAND, "sha256": SHA,
            "license": {**client.calls[0][1]["license"], "valid_from": None, "valid_until": None, "note": ""},
            "chunks": [{"chunk_id": "one"}],
        })
        result = await tasks._query_brandvault_task(
            task_id="tsk_1", asset_uid=UID, session=session, tenant_id=TENANT,
            asset_version_id="v1", receipt=receipt,
        )
    assert result.get("brandvault_adopted") is True
    assert result.get("brandvault_permission_recheck") == "passed"


@pytest.mark.parametrize("code,body", [(404, b""), (200, b"not a subtitle")])
async def test_bad_subtitles_leave_no_partial_video(code, body):
    class BrokenSubtitles(FakeBrandvault):
        def __call__(self, req):
            if req.url.path.endswith("/subtitles"):
                return httpx.Response(code, content=body)
            return super().__call__(req)

    storage = InMemoryObjectStorage()
    with pytest.raises(ValidationError):
        await _adapter(BrokenSubtitles(), storage)(
            task_id="gtk_1", tenant_id=TENANT, stage="render", source_snapshot=_snapshot(),
        )
    assert not storage.contents
