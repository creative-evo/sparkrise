"""抖音官方直连发布适配器单测（63 号 D4 / P-W1）。

覆盖：
1. 未配置 token → 构造即 ``PortNotConfiguredError``，0 HTTP 调用；
2. 有 token 但未注入 ``media_loader`` → 调用前 fail-closed，0 HTTP 调用；
3. 2xx 且带作品 id → ``confirmed``（external_publish_id=item_id）；
4. 2xx 缺作品 id → ``unknown``；超时/5xx → ``unknown``；
5. 401/403 → ``failed``；400/409/422 → ``rejected``；
6. 图文分支（source_snapshot.image_refs）按序上传图片后调 create_image_text；
7. 所有请求域名只允许 ``open.douyin.com`` 且 ``follow_redirects=False``；
8. token 不进日志。
"""

from __future__ import annotations

import logging

import httpx
import pytest

from sparkrise.common.config.settings import Settings
from sparkrise.common.external_ports import (
    CAP_DISTRIBUTION_PUBLISH,
    PortNotConfiguredError,
)
from sparkrise.modules.distribution.infrastructure.adapters.official_publish import (
    CREATE_IMAGE_TEXT_PATH,
    CREATE_VIDEO_PATH,
    OFFICIAL_DOUYIN_BASE_URL,
    UPLOAD_IMAGE_PATH,
    UPLOAD_VIDEO_PATH,
    OfficialDouyinPublishAdapter,
)

SECRET_TOKEN = "douyin-token-MUST-NOT-BE-LOGGED-9f3a"


def _settings(**overrides: object) -> Settings:
    base: dict[str, object] = {
        "release_id": "test-release",
        "db_user": "u",
        "db_password": "p",
        "redis_cache_password": "p",
        "redis_work_password": "p",
    }
    base.update(overrides)
    return Settings(**base)  # type: ignore[arg-type]


def _settings_with_token() -> Settings:
    return _settings(distribution_douyin_access_token=SECRET_TOKEN)


class FakeClient:
    """记录请求的 httpx 替身：按顺序返回响应或抛异常。"""

    def __init__(self, responses: list[httpx.Response | Exception]) -> None:
        self._responses = list(responses)
        self.calls: list[dict] = []

    async def post(self, url: str, **kwargs) -> httpx.Response:
        self.calls.append({"url": url, "kwargs": kwargs})
        if not self._responses:
            return httpx.Response(500, json={"error_code": "no_more_fake"})
        nxt = self._responses.pop(0)
        if isinstance(nxt, Exception):
            raise nxt
        return nxt

    async def aclose(self) -> None:  # pragma: no cover - 仅自建 client 会调用
        return None


def _video_loader(**_kwargs) -> dict:
    return {"video": b"fake-mp4-bytes", "cover": b"fake-jpg-bytes"}


def _video_only_loader(**_kwargs) -> dict:
    return {"video": b"fake-mp4-bytes"}


def _image_loader(**_kwargs) -> dict:
    return {"images": [b"img-1", b"img-2"]}


def _call_kwargs(**overrides) -> dict:
    base = {
        "publish_id": "pub_1",
        "tenant_id": "tnt_1",
        "platform": "douyin",
        "platform_account_id": "pa_1",
        "artifact_id": "art_1",
        "title": "标题",
        "source_snapshot": {"caption": {"title": "标题", "description": "正文", "tags": ["a"]}},
        "payload": {},
    }
    base.update(overrides)
    return base


# ---------------------------------------------------------------------------
# 未配置 / 无素材端口：fail-closed，0 HTTP
# ---------------------------------------------------------------------------


class TestFailClosed:
    def test_missing_token_raises_port_not_configured(self) -> None:
        with pytest.raises(PortNotConfiguredError) as caught:
            OfficialDouyinPublishAdapter(_settings())
        assert caught.value.capability == CAP_DISTRIBUTION_PUBLISH
        assert caught.value.task_name

    def test_empty_token_raises_port_not_configured(self) -> None:
        with pytest.raises(PortNotConfiguredError):
            OfficialDouyinPublishAdapter(_settings(distribution_douyin_access_token=""))

    async def test_no_media_loader_raises_before_any_http(self) -> None:
        client = FakeClient([])
        adapter = OfficialDouyinPublishAdapter(_settings_with_token(), client=client)
        with pytest.raises(PortNotConfiguredError) as caught:
            await adapter(**_call_kwargs())
        assert caught.value.capability == CAP_DISTRIBUTION_PUBLISH
        assert client.calls == []

    async def test_non_douyin_platform_rejected(self) -> None:
        from sparkrise.common.contracts.errors import ValidationError

        client = FakeClient([])
        adapter = OfficialDouyinPublishAdapter(
            _settings_with_token(), client=client, media_loader=_video_loader
        )
        with pytest.raises(ValidationError):
            await adapter(**_call_kwargs(platform="xiaohongshu"))
        assert client.calls == []

    async def test_empty_media_bundle_fails_without_http(self) -> None:
        client = FakeClient([])
        adapter = OfficialDouyinPublishAdapter(
            _settings_with_token(), client=client, media_loader=lambda **_: {}
        )
        out = await adapter(**_call_kwargs())
        assert out["outcome_state"] == "failed"
        assert out["error_code"] == "media_not_resolvable"
        assert client.calls == []


# ---------------------------------------------------------------------------
# 视频分支
# ---------------------------------------------------------------------------


class TestVideoPublish:
    async def test_2xx_with_item_id_confirmed(self) -> None:
        client = FakeClient(
            [
                httpx.Response(200, json={"data": {"video": {"video_id": "v_1"}}}),
                httpx.Response(200, json={"data": {"image": {"image_id": "cover_1"}}}),
                httpx.Response(200, json={"data": {"item_id": "item_1"}}),
            ]
        )
        adapter = OfficialDouyinPublishAdapter(
            _settings_with_token(), client=client, media_loader=_video_loader
        )
        out = await adapter(**_call_kwargs())
        assert out["outcome_state"] == "confirmed"
        assert out["external_publish_id"] == "item_1"
        urls = [c["url"] for c in client.calls]
        assert urls[0] == OFFICIAL_DOUYIN_BASE_URL + UPLOAD_VIDEO_PATH
        assert urls[1] == OFFICIAL_DOUYIN_BASE_URL + UPLOAD_IMAGE_PATH
        assert urls[2] == OFFICIAL_DOUYIN_BASE_URL + CREATE_VIDEO_PATH
        # 创建请求带 video_id + 文本
        create_body = client.calls[2]["kwargs"]["json"]
        assert create_body["video_id"] == "v_1"
        assert "标题" in create_body["text"]

    async def test_2xx_missing_item_id_is_unknown(self) -> None:
        client = FakeClient(
            [
                httpx.Response(200, json={"data": {"video": {"video_id": "v_1"}}}),
                httpx.Response(200, json={"data": {}}),
            ]
        )
        adapter = OfficialDouyinPublishAdapter(
            _settings_with_token(), client=client, media_loader=_video_only_loader
        )
        out = await adapter(**_call_kwargs())
        assert out["outcome_state"] == "unknown"
        assert out["error_code"] == "missing_external_id"

    async def test_create_5xx_is_unknown(self) -> None:
        client = FakeClient(
            [
                httpx.Response(200, json={"data": {"video": {"video_id": "v_1"}}}),
                httpx.Response(503, json={"error_code": "busy"}),
            ]
        )
        adapter = OfficialDouyinPublishAdapter(
            _settings_with_token(), client=client, media_loader=_video_only_loader
        )
        out = await adapter(**_call_kwargs())
        assert out["outcome_state"] == "unknown"
        assert out["error_code"] == "platform_503"

    async def test_timeout_is_unknown(self) -> None:
        client = FakeClient([httpx.ReadTimeout("read timeout")])
        adapter = OfficialDouyinPublishAdapter(
            _settings_with_token(), client=client, media_loader=_video_loader
        )
        out = await adapter(**_call_kwargs())
        assert out["outcome_state"] == "unknown"
        assert out["error_code"] == "transport_error"

    async def test_401_is_failed(self) -> None:
        client = FakeClient([httpx.Response(401, json={"data": {"error_code": "expired"}})])
        adapter = OfficialDouyinPublishAdapter(
            _settings_with_token(), client=client, media_loader=_video_loader
        )
        out = await adapter(**_call_kwargs())
        assert out["outcome_state"] == "failed"
        assert "platform_unauthorized:401" == out["error_code"]

    async def test_403_on_create_is_failed(self) -> None:
        client = FakeClient(
            [
                httpx.Response(200, json={"data": {"video": {"video_id": "v_1"}}}),
                httpx.Response(403, json={"data": {"error_code": "no_scope"}}),
            ]
        )
        adapter = OfficialDouyinPublishAdapter(
            _settings_with_token(), client=client, media_loader=_video_only_loader
        )
        out = await adapter(**_call_kwargs())
        assert out["outcome_state"] == "failed"
        assert out["error_code"] == "platform_unauthorized:403"

    @pytest.mark.parametrize("status", [400, 409, 422])
    async def test_platform_reject_statuses_are_rejected(self, status: int) -> None:
        client = FakeClient(
            [
                httpx.Response(200, json={"data": {"video": {"video_id": "v_1"}}}),
                httpx.Response(status, json={"data": {"error_code": "content_violation"}}),
            ]
        )
        adapter = OfficialDouyinPublishAdapter(
            _settings_with_token(), client=client, media_loader=_video_only_loader
        )
        out = await adapter(**_call_kwargs())
        assert out["outcome_state"] == "rejected"
        assert out["error_code"] == "content_violation"

    async def test_upload_missing_video_id_unknown(self) -> None:
        client = FakeClient([httpx.Response(200, json={"data": {}})])
        adapter = OfficialDouyinPublishAdapter(
            _settings_with_token(), client=client, media_loader=_video_loader
        )
        out = await adapter(**_call_kwargs())
        assert out["outcome_state"] == "unknown"
        assert out["error_code"] == "missing_video_id"

    async def test_loader_exception_is_failed_without_http(self) -> None:
        def _boom(**_kwargs):
            raise RuntimeError("object missing")

        client = FakeClient([])
        adapter = OfficialDouyinPublishAdapter(
            _settings_with_token(), client=client, media_loader=_boom
        )
        out = await adapter(**_call_kwargs())
        assert out["outcome_state"] == "failed"
        assert out["error_code"] == "media_not_resolvable"
        assert client.calls == []

    async def test_open_id_from_snapshot_not_pa_id(self) -> None:
        """open_id 必须取 snapshot 里的抖音 open_id，不是本地 pa_id。

        P3：官方适配器 ``open_id = snapshot.get("open_id") or platform_account_id``，
        而 ``platform_account_id`` 是本地 pa_id（内部主键），不能当 open_id 外发。
        """
        client = FakeClient(
            [
                httpx.Response(200, json={"data": {"video": {"video_id": "v_1"}}}),
                httpx.Response(200, json={"data": {"item_id": "item_1"}}),
            ]
        )
        adapter = OfficialDouyinPublishAdapter(
            _settings_with_token(), client=client, media_loader=_video_only_loader
        )
        out = await adapter(
            **_call_kwargs(
                platform_account_id="pa_local_123",
                source_snapshot={
                    "open_id": "douyin_open_abc",
                    "caption": {"title": "标题"},
                },
            )
        )
        assert out["outcome_state"] == "confirmed"
        assert client.calls[0]["kwargs"]["params"]["open_id"] == "douyin_open_abc"


# ---------------------------------------------------------------------------
# 图文分支
# ---------------------------------------------------------------------------


class TestImageTextPublish:
    async def test_images_uploaded_in_order_then_create_image_text(self) -> None:
        client = FakeClient(
            [
                httpx.Response(200, json={"data": {"image": {"image_id": "img_id_1"}}}),
                httpx.Response(200, json={"data": {"image": {"image_id": "img_id_2"}}}),
                httpx.Response(200, json={"data": {"item_id": "item_img_1"}}),
            ]
        )
        adapter = OfficialDouyinPublishAdapter(
            _settings_with_token(), client=client, media_loader=_image_loader
        )
        out = await adapter(
            **_call_kwargs(
                source_snapshot={
                    "image_refs": ["assets/1.png", "assets/2.png"],
                    "caption": {"title": "图文标题"},
                }
            )
        )
        assert out["outcome_state"] == "confirmed"
        assert out["external_publish_id"] == "item_img_1"
        urls = [c["url"] for c in client.calls]
        assert urls == [
            OFFICIAL_DOUYIN_BASE_URL + UPLOAD_IMAGE_PATH,
            OFFICIAL_DOUYIN_BASE_URL + UPLOAD_IMAGE_PATH,
            OFFICIAL_DOUYIN_BASE_URL + CREATE_IMAGE_TEXT_PATH,
        ]
        create_body = client.calls[2]["kwargs"]["json"]
        assert create_body["image_ids"] == ["img_id_1", "img_id_2"]
        assert "图文标题" in create_body["text"]

    async def test_image_branch_without_images_fails(self) -> None:
        client = FakeClient([])
        adapter = OfficialDouyinPublishAdapter(
            _settings_with_token(), client=client, media_loader=lambda **_: {}
        )
        out = await adapter(
            **_call_kwargs(source_snapshot={"image_refs": ["a.png"]})
        )
        assert out["outcome_state"] == "failed"
        assert out["error_code"] == "media_not_resolvable"
        assert client.calls == []


# ---------------------------------------------------------------------------
# 域名白名单 / 重定向 / 凭据不泄漏
# ---------------------------------------------------------------------------


class TestSecurity:
    async def test_only_open_douyin_and_no_redirects(self) -> None:
        client = FakeClient(
            [
                httpx.Response(200, json={"data": {"video": {"video_id": "v_1"}}}),
                httpx.Response(200, json={"data": {"item_id": "item_1"}}),
            ]
        )
        adapter = OfficialDouyinPublishAdapter(
            _settings_with_token(),
            client=client,
            media_loader=lambda **_: {"video": b"mp4"},
        )
        await adapter(**_call_kwargs())
        assert client.calls
        for call in client.calls:
            assert call["url"].startswith("https://open.douyin.com/")
            assert call["kwargs"]["follow_redirects"] is False
            assert call["kwargs"]["headers"]["access-token"] == SECRET_TOKEN

    async def test_disallowed_url_rejected(self) -> None:
        from sparkrise.modules.distribution.infrastructure.adapters.official_publish import (
            _ensure_allowed_url,
        )
        from sparkrise.common.contracts.errors import ValidationError

        _ensure_allowed_url("https://open.douyin.com/api/douyin/v1/video/create_video/")
        for bad in (
            "http://open.douyin.com/x",
            "https://evil.example.com/x",
            "https://open.douyin.com.evil.com/x",
            "https://open.douyin.com@evil.com/x",
        ):
            with pytest.raises(ValidationError):
                _ensure_allowed_url(bad)

    async def test_token_not_logged(self, caplog: pytest.LogCaptureFixture) -> None:
        caplog.set_level(logging.DEBUG)
        client = FakeClient([httpx.ReadTimeout("timeout")])
        adapter = OfficialDouyinPublishAdapter(
            _settings_with_token(), client=client, media_loader=_video_loader
        )
        await adapter(**_call_kwargs())
        assert SECRET_TOKEN not in caplog.text

    def test_repr_does_not_leak_token(self) -> None:
        adapter = OfficialDouyinPublishAdapter(_settings_with_token())
        assert SECRET_TOKEN not in repr(adapter.__dict__)


# ---------------------------------------------------------------------------
# 注册器：官方直连优先、禁止与网关双路同发
# ---------------------------------------------------------------------------


class TestRegistryMutualExclusion:
    def _gateway_settings(self, **overrides: object) -> Settings:
        base: dict[str, object] = {
            "distribution_base_url": "https://gw.local",
            "distribution_api_key": "gw-key",
        }
        base.update(overrides)
        return _settings(**base)

    def test_official_token_preferred_over_gateway(self) -> None:
        from sparkrise.app import provider_registry as registry
        from sparkrise.common.external_ports import get_port, reset_ports
        from sparkrise.modules.distribution.infrastructure.adapters.http_publish import (
            HttpPublishAdapter,
        )

        reset_ports()
        try:
            settings = self._gateway_settings(
                distribution_douyin_access_token=SECRET_TOKEN
            )
            registry.register_configured_ports(settings)
            port = get_port(CAP_DISTRIBUTION_PUBLISH)
            assert isinstance(port, OfficialDouyinPublishAdapter)
            assert not isinstance(port, HttpPublishAdapter)
            # 诊断状态与真实注册一致
            assert registry.media_capability_state(settings)[CAP_DISTRIBUTION_PUBLISH] is True
        finally:
            reset_ports()

    def test_no_token_keeps_gateway_adapter(self) -> None:
        from sparkrise.app import provider_registry as registry
        from sparkrise.common.external_ports import get_port, reset_ports
        from sparkrise.modules.distribution.infrastructure.adapters.http_publish import (
            HttpPublishAdapter,
        )

        reset_ports()
        try:
            registry.register_configured_ports(self._gateway_settings())
            port = get_port(CAP_DISTRIBUTION_PUBLISH)
            assert isinstance(port, HttpPublishAdapter)
        finally:
            reset_ports()

    def test_nothing_registered_without_any_config(self) -> None:
        from sparkrise.app import provider_registry as registry
        from sparkrise.common.external_ports import get_port, reset_ports

        reset_ports()
        try:
            settings = _settings()
            registry.register_configured_ports(settings)
            assert get_port(CAP_DISTRIBUTION_PUBLISH) is None
            assert registry.media_capability_state(settings)[CAP_DISTRIBUTION_PUBLISH] is False
        finally:
            reset_ports()
