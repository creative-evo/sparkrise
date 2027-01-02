"""B-studio / briefs-plan / shotcards 客户端与监控映射测试（契约 §12，70 号「未接」清单）。

覆盖 brandvault.py 里 12/28 新增端点对应的方法：resume / studio 下载 / plan / shotcards，
以及 ``_operation_of`` 的有限操作名映射（须与 ``signals._BV_OPERATIONS`` 白名单一致）。
"""
from __future__ import annotations

import json
import os
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from sparkrise.common.contracts.errors import ValidationError
from sparkrise.common.observability.signals import _BV_OPERATIONS
from sparkrise.common.providers.brandvault import (
    BrandvaultClient,
    _operation_of,
    brandvault_config_problem,
)


def _settings(**kw: Any) -> Any:
    base = dict(
        brandvault_download_prefix="https://oss.example/approved/",
        brandvault_base_url="http://brandvault:8080",
        brandvault_api_token="tok",
        brandvault_timeout_seconds=5.0,
    )
    base.update(kw)
    return SimpleNamespace(**base)


def _client(handler) -> BrandvaultClient:
    return BrandvaultClient(_settings(), transport=httpx.MockTransport(handler))


class TestStudioPlanClient:
    async def test_submit_studio_path_and_body(self) -> None:
        seen: dict[str, Any] = {}

        def h(req: httpx.Request) -> httpx.Response:
            seen["method"], seen["path"] = req.method, req.url.path
            seen["body"] = json.loads(req.content)
            return httpx.Response(202, json={"job_id": "job_1", "status": "queued"})

        body = await _client(h).submit_studio({"brand_id": "b", "topic": "选题", "duration_sec": 30})
        assert body["job_id"] == "job_1"
        assert seen == {"method": "POST", "path": "/ai/studio",
                        "body": {"brand_id": "b", "topic": "选题", "duration_sec": 30}}

    async def test_get_studio_path(self) -> None:
        seen: list[str] = []

        def h(req: httpx.Request) -> httpx.Response:
            seen.append(req.url.path)
            return httpx.Response(200, json={"job_id": "job_1", "status": "done"})

        assert (await _client(h).get_studio("job_1"))["status"] == "done"
        assert seen == ["/ai/studio/job_1"]

    async def test_resume_studio_sends_empty_json_by_default(self) -> None:
        seen: dict[str, Any] = {}

        def h(req: httpx.Request) -> httpx.Response:
            seen["path"], seen["body"] = req.url.path, json.loads(req.content)
            return httpx.Response(202, json={"job_id": "job_1", "status": "running"})

        await _client(h).resume_studio("job_1")
        assert seen == {"path": "/ai/studio/job_1/resume", "body": {}}

    async def test_resume_studio_passes_body(self) -> None:
        seen: dict[str, Any] = {}

        def h(req: httpx.Request) -> httpx.Response:
            seen["body"] = json.loads(req.content)
            return httpx.Response(202, json={"job_id": "job_1", "status": "running"})

        await _client(h).resume_studio("job_1", {"max_video_tokens": 300_000})
        assert seen["body"] == {"max_video_tokens": 300_000}

    async def test_download_studio_video_follows_redirect_without_token(self) -> None:
        seen: list[tuple[str, str | None]] = []

        def h(req: httpx.Request) -> httpx.Response:
            seen.append((req.url.host, req.headers.get("authorization")))
            if req.url.host == "brandvault":
                assert req.url.path == "/ai/studio/job_1/video"
                return httpx.Response(307, headers={"location": "https://oss.example/approved/job_1.mp4?sig=1"})
            return httpx.Response(200, content=b"mp4-bytes")

        path = await _client(h).download_studio_video("job_1")
        try:
            with open(path, "rb") as fh:
                assert fh.read() == b"mp4-bytes"
        finally:
            os.unlink(path)
        assert seen == [("brandvault", "Bearer tok"), ("oss.example", None)]

    async def test_download_studio_keyframes(self) -> None:
        def h(req: httpx.Request) -> httpx.Response:
            assert req.url.path == "/ai/studio/job_1/keyframes"
            return httpx.Response(200, content=b"\xff\xd8\xff\xd9")

        path = await _client(h).download_studio_keyframes("job_1")
        try:
            assert open(path, "rb").read() == b"\xff\xd8\xff\xd9"
        finally:
            os.unlink(path)

    async def test_download_studio_subtitles_none_on_404(self) -> None:
        def h(req: httpx.Request) -> httpx.Response:
            if req.url.path.endswith("subtitles"):
                return httpx.Response(404, json={"error_code": "E5002", "message": "无字幕", "retryable": False})
            return httpx.Response(200, json={})

        assert await _client(h).download_studio_subtitles("job_1") is None

    async def test_submit_plan_path_and_body(self) -> None:
        seen: dict[str, Any] = {}

        def h(req: httpx.Request) -> httpx.Response:
            seen["path"], seen["body"] = req.url.path, json.loads(req.content)
            return httpx.Response(202, json={"plan_id": "plan_1", "status": "queued"})

        body = await _client(h).submit_plan({"brand_id": "b", "brief": "一句话需求", "n": 3})
        assert body["plan_id"] == "plan_1"
        assert seen == {"path": "/ai/briefs/plan", "body": {"brand_id": "b", "brief": "一句话需求", "n": 3}}

    async def test_get_plan_path(self) -> None:
        seen: list[str] = []

        def h(req: httpx.Request) -> httpx.Response:
            seen.append(req.url.path)
            return httpx.Response(200, json={"plan_id": "plan_1", "status": "done", "candidates": []})

        assert (await _client(h).get_plan("plan_1"))["status"] == "done"
        assert seen == ["/ai/briefs/plan/plan_1"]

    async def test_get_shotcards_path(self) -> None:
        seen: list[str] = []

        def h(req: httpx.Request) -> httpx.Response:
            seen.append(req.url.path)
            return httpx.Response(200, json={"asset_uid": "ast_1", "shots": 3,
                                             "files": {"SHOTS.md": "shots/SHOTS.md"}})

        body = await _client(h).get_shotcards("ast_1")
        assert body["shots"] == 3
        assert seen == ["/ai/assets/ast_1/shotcards"]

    @pytest.mark.parametrize("bad", ["../x", "a/b", "a?x=1", "a%2fb"])
    async def test_rejects_unsafe_id_in_new_methods(self, bad: str) -> None:
        h = lambda r: httpx.Response(200, json={})  # noqa: E731
        for call in (
            lambda c: c.get_studio(bad),
            lambda c: c.resume_studio(bad),
            lambda c: c.download_studio_video(bad),
            lambda c: c.get_plan(bad),
            lambda c: c.get_shotcards(bad),
        ):
            with pytest.raises(ValidationError):
                await call(_client(h))

    async def test_ca_bundle_overrides_verify(self) -> None:
        c = BrandvaultClient(
            _settings(brandvault_ca_bundle="/certs/server.crt"),
            transport=httpx.MockTransport(lambda r: httpx.Response(200, json={})),
        )
        assert c._ca_bundle == "/certs/server.crt"
        c2 = BrandvaultClient(
            _settings(),
            transport=httpx.MockTransport(lambda r: httpx.Response(200, json={})),
        )
        assert c2._ca_bundle == ""


class TestOperationOf:
    @pytest.mark.parametrize(
        ("path", "expected"),
        [
            ("/ai/studio", "submit_studio"),
            ("/ai/studio/job_1", "get_studio"),
            ("/ai/studio/job_1/resume", "resume_studio"),
            ("/ai/studio/job_1/keyframes", "download_keyframes"),
            ("/ai/studio/job_1/video", "download_video"),
            ("/ai/studio/job_1/subtitles", "download_subtitles"),
            ("/ai/briefs/plan", "submit_plan"),
            ("/ai/briefs/plan/plan_1", "get_plan"),
            ("/ai/assets/ast_1/shotcards", "get_shotcards"),
            ("/ai/assets/ast_1", "get_asset"),
            ("/ai/edits/edt_1", "get_edit"),
            ("/ai/unknown/x", "other"),
        ],
    )
    def test_mapping(self, path: str, expected: str) -> None:
        assert _operation_of("GET", path) == expected

    def test_new_ops_are_whitelisted_in_signals(self) -> None:
        for op in ("submit_studio", "get_studio", "resume_studio", "download_keyframes",
                   "submit_plan", "get_plan", "get_shotcards"):
            assert op in _BV_OPERATIONS

    def test_config_problem_unchanged(self) -> None:
        assert brandvault_config_problem(_settings()) is None


class TestRouteViewsPassthrough:
    """路由视图必须把 BV 关键字段透传给前端（否则前端看不到门禁原因/预算/质检/凭证）。"""

    def test_studio_job_view_passes_all_studio_out_fields(self) -> None:
        from sparkrise.modules.production.api.routes.studio import _job_view

        raw = {
            "job_id": "job_1", "brand_id": "b", "request_id": "r", "status": "needs_human",
            "stage": "keyframes", "progress": 50, "duration_sec": 30, "resolution": "720p",
            "video_model": "seedance-2.6", "video_model_id": "doubao-seedance-2-6-261215",
            "max_video_tokens": 300_000, "estimated_video_tokens": 220_000, "spent_video_tokens": 1_200,
            "script_duration_sec": 28.5, "needs_human": "门禁：关键帧待确认",
            "script_problems": ["第 2 段缺卖点"], "qa": {"passed": False},
            "manifest": {"sources": []}, "output": {"video_object_key": "studio/job_1/v.mp4"},
            "error_code": None, "error_message": None, "retryable": False,
            "created_at": "2027-01-01T00:00:00Z", "updated_at": "2027-01-01T00:01:00Z",
        }
        view = _job_view(raw).model_dump()
        for key, value in raw.items():
            assert view[key] == value, key

    def test_batch_view_passes_rejected_and_counts(self) -> None:
        from sparkrise.modules.production.api.routes.batches import _batch_view

        raw = {
            "batch_id": "bat_1", "requested": 20, "generated": 8,
            "shortfall_reason": "候选不足", "pool_sizes": {"hook": 5},
            "rejected_candidates": [{"slot": "hook", "clip_key": "chk_1", "reason": "LICENSE_MISSING"}],
            "diversity": {"min_pairwise_distance": 3}, "status_counts": {"queued": 8},
            "variants": [{"index": 0, "edit_id": "edt_1"}],
        }
        view = _batch_view(raw).model_dump()
        for key in ("requested", "pool_sizes", "rejected_candidates", "diversity", "status_counts"):
            assert view[key] == raw[key], key
        assert view["batch_id"] == "bat_1"

    def test_batch_view_tolerates_missing_optional_fields(self) -> None:
        from sparkrise.modules.production.api.routes.batches import _batch_view

        view = _batch_view({"generated": 0}, fallback_batch_id="bat_x").model_dump()
        assert view["batch_id"] == "bat_x"
        assert view["rejected_candidates"] == []
        assert view["requested"] is None
