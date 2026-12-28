"""抖音官方开放平台**直连**发布适配器（63 号 D4 / P-W1 骨架）。

## 与网关适配器的关系（禁止双路同发）

``http_publish.HttpPublishAdapter`` 是旧的平台网关路径（保留不删）；
本文件是官方直连路径。``app/provider_registry.py`` 二选一注册
``distribution.publish``：配置了 ``SPARKRISE_DISTRIBUTION_DOUYIN_ACCESS_TOKEN``
时优先注册本适配器，否则保持网关适配器原逻辑。**同一进程只有一个实现**。

## 契约（与 ``http_publish`` 相同）

调用点在 ``modules/distribution/application/tasks.py``：返回
``{outcome_state, external_publish_id, published_url, error_code}``，
``outcome_state ∈ {unknown, confirmed, failed, rejected}``：

| 情况 | 返回 |
| --- | --- |
| 创建接口 2xx 且带作品 ID（``item_id``） | ``confirmed`` |
| 2xx 但缺作品 ID | ``unknown``（错误码 ``missing_external_id``） |
| 400 / 409 / 422（平台明确拒绝） | ``rejected`` |
| 401 / 403（鉴权失效，明确未创建） | ``failed`` |
| 5xx / 超时 / 连接错误 | ``unknown``（**可能已创建，禁止重发**） |

## 媒体素材（P-W1 不接真实对象存储）

63 §C3 要求「抖音由后端上传视频与可选封面，校验文件实际内容」。P-W1 尚未接入
asset 对象存储读取端口，因此：

- 未注入 ``media_loader``（默认）→ 构造后调用时 **fail-closed**，在发起任何
  HTTP 请求之前抛 ``PortNotConfiguredError(CAP_DISTRIBUTION_PUBLISH)``；
- W2/W3 注入 ``media_loader`` 即可（签名见 :data:`MediaLoader`），无需改本类
  的 HTTP 流程或注册逻辑：
  ``loader(artifact_id=..., artifact_revision=..., source_snapshot=...,
  tenant_id=...) ->
  {"video": bytes | {"filename", "content"},
   "images": [bytes | {"filename", "content"}, ...],   # 图文分支按序上传
   "cover": bytes | {"filename", "content"} | None}``

## 官方域名与重定向

只允许 ``https://open.douyin.com``（请求前再次校验 URL 主机）；每次请求都带
``follow_redirects=False``——重定向到非白名单域会把 ``access-token`` 头送给
第三方。凭据（token）只进请求头 ``access-token``，不进日志。

## 流程（抖音开放平台 ``video.create.bind`` 口径）

- 视频：``POST /api/douyin/v1/video/upload_video/`` 取 ``video_id`` →
  （可选）上传封面 → ``POST /api/douyin/v1/video/create_video/``；
- 图文（``source_snapshot.image_refs`` 非空）：按顺序逐张
  ``POST /api/douyin/v1/video/upload_image/`` 取 ``image_id`` →
  ``POST /api/douyin/v1/video/create_image_text/``。
"""

from __future__ import annotations

import inspect
from typing import Any, Callable
from urllib.parse import urljoin, urlparse

import httpx
from pydantic import SecretStr

from sparkrise.common.config.settings import Settings
from sparkrise.common.contracts.errors import ReasonCode, ValidationError
from sparkrise.common.external_ports import (
    CAP_DISTRIBUTION_PUBLISH,
    PortNotConfiguredError,
)
from sparkrise.common.observability.logging import get_logger, log_extra

log = get_logger("distribution.adapters.official_publish")

TASK_NAME_OFFICIAL_PUBLISH = "sr.distribution.publish.douyin_official"

#: 官方开放平台域名（白名单唯一入口）
OFFICIAL_DOUYIN_BASE_URL = "https://open.douyin.com"
_ALLOWED_HOST = "open.douyin.com"

UPLOAD_VIDEO_PATH = "/api/douyin/v1/video/upload_video/"
CREATE_VIDEO_PATH = "/api/douyin/v1/video/create_video/"
UPLOAD_IMAGE_PATH = "/api/douyin/v1/video/upload_image/"
CREATE_IMAGE_TEXT_PATH = "/api/douyin/v1/video/create_image_text/"

#: 平台明确拒绝的状态码（其余 4xx 按鉴权/参数问题算 failed）
_REJECT_STATUSES = frozenset({400, 409, 422})

#: 媒体读取端口注入签名（W2/W3 由 asset 端口实现）
MediaLoader = Callable[..., Any]


class OfficialDouyinPublishAdapter:
    """抖音官方开放平台直连发布（仅抖音；失败闭环见模块 docstring）。

    :raises PortNotConfiguredError: 未配置 ``distribution_douyin_access_token``
    """

    def __init__(
        self,
        settings: Settings,
        *,
        client: httpx.AsyncClient | None = None,
        media_loader: MediaLoader | None = None,
        token: Any = None,
    ) -> None:
        secret = (
            token
            if token is not None
            else getattr(settings, "distribution_douyin_access_token", None)
        )
        token_text = _secret(secret)
        if not token_text:
            raise PortNotConfiguredError(
                CAP_DISTRIBUTION_PUBLISH, task_name=TASK_NAME_OFFICIAL_PUBLISH
            )
        # 用 SecretStr 包住 token：`__dict__`/日志 repr 都不出现明文
        self._token = SecretStr(token_text)
        self._base_url = OFFICIAL_DOUYIN_BASE_URL
        # 发布是长动作（上传+转码），超时沿用网关适配器口径（×2）
        self._timeout = float(settings.adapter_http_timeout_seconds) * 2
        self._client = client
        self._media_loader = media_loader

    async def __call__(
        self,
        *,
        publish_id: str,
        tenant_id: str,
        platform: str,
        platform_account_id: str,
        artifact_id: str,
        title: str | None = None,
        source_snapshot: dict[str, Any] | None = None,
        payload: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        if str(platform or "").strip().lower() != "douyin":
            raise ValidationError(
                message="官方直连适配器只支持 douyin 平台",
                reason=ReasonCode.VALIDATION_FAILED,
            )
        if not artifact_id:
            raise ValidationError(
                message="发布缺少 artifact_id",
                reason=ReasonCode.VALIDATION_FAILED,
            )
        # **fail-closed**：没有素材读取端口就不发起任何 HTTP（也不伪造成功）
        if self._media_loader is None:
            raise PortNotConfiguredError(
                CAP_DISTRIBUTION_PUBLISH, task_name=TASK_NAME_OFFICIAL_PUBLISH
            )

        snapshot = source_snapshot if isinstance(source_snapshot, dict) else {}
        open_id = str(snapshot.get("open_id") or platform_account_id or "")
        revision = int(snapshot.get("artifact_revision") or 1)
        try:
            bundle = self._media_loader(
                artifact_id=artifact_id,
                artifact_revision=revision,
                source_snapshot=snapshot,
                tenant_id=tenant_id,
            )
            if inspect.isawaitable(bundle):
                bundle = await bundle
        except PortNotConfiguredError:
            raise
        except Exception as exc:  # noqa: BLE001 - 素材读取失败：明确未外发
            log.warning(
                "素材读取失败（未发起平台请求）",
                extra=log_extra(
                    event_name="distribution.publish.media_unavailable",
                    operation_id=publish_id,
                    error_type=type(exc).__name__,
                ),
            )
            return _outcome("failed", error_code="media_not_resolvable")
        if not isinstance(bundle, dict):
            return _outcome("failed", error_code="media_not_resolvable")

        text = _caption_text(title, snapshot)
        is_image_text = bool(snapshot.get("image_refs")) or bool(bundle.get("images"))

        client = self._client or httpx.AsyncClient(
            timeout=httpx.Timeout(self._timeout), follow_redirects=False
        )
        owns = self._client is None
        try:
            if is_image_text:
                return await self._publish_image_text(
                    client,
                    open_id=open_id,
                    text=text,
                    images=bundle.get("images") or [],
                    publish_id=publish_id,
                )
            return await self._publish_video(
                client,
                open_id=open_id,
                text=text,
                video=bundle.get("video"),
                cover=bundle.get("cover"),
                publish_id=publish_id,
            )
        finally:
            if owns:
                await client.aclose()

    # ---- 视频：上传视频 → 可选封面 → 创建视频 -----------------------

    async def _publish_video(
        self,
        client: httpx.AsyncClient,
        *,
        open_id: str,
        text: str,
        video: Any,
        cover: Any,
        publish_id: str,
    ) -> dict[str, Any]:
        video_item = _media_item(video, "video.mp4")
        if video_item is None:
            return _outcome("failed", error_code="media_not_resolvable")
        video_name, video_bytes = video_item

        response = await self._post(
            client,
            UPLOAD_VIDEO_PATH,
            open_id=open_id,
            files={"video": (video_name, video_bytes, "video/mp4")},
        )
        if response is None:
            return _transport_unknown(publish_id)
        failed = _interpret_upload(response, kind="video_id", stage="video")
        if isinstance(failed, dict):
            return failed
        video_id = failed

        body: dict[str, Any] = {"video_id": video_id, "text": text}
        if cover is not None:
            cover_item = _media_item(cover, "cover.jpg")
            if cover_item is None:
                return _outcome("failed", error_code="media_not_resolvable")
            cover_name, cover_bytes = cover_item
            cover_resp = await self._post(
                client,
                UPLOAD_IMAGE_PATH,
                open_id=open_id,
                files={"image": (cover_name, cover_bytes, "image/jpeg")},
            )
            if cover_resp is None:
                return _transport_unknown(publish_id)
            cover_out = _interpret_upload(cover_resp, kind="image_id", stage="cover")
            if isinstance(cover_out, dict):
                return cover_out
            # 可选封面：上传后把封面素材引用随创建请求提交
            body["cover_image_id"] = cover_out

        create_resp = await self._post(
            client, CREATE_VIDEO_PATH, open_id=open_id, json_body=body
        )
        if create_resp is None:
            return _transport_unknown(publish_id)
        return self._interpret_create(create_resp, publish_id=publish_id)

    # ---- 图文：有序上传图片 → 创建图文 --------------------------------

    async def _publish_image_text(
        self,
        client: httpx.AsyncClient,
        *,
        open_id: str,
        text: str,
        images: Any,
        publish_id: str,
    ) -> dict[str, Any]:
        if not isinstance(images, (list, tuple)) or not images:
            return _outcome("failed", error_code="media_not_resolvable")
        image_ids: list[str] = []
        for index, raw in enumerate(images):
            item = _media_item(raw, f"image_{index}.jpg")
            if item is None:
                return _outcome("failed", error_code="media_not_resolvable")
            name, content = item
            mime = "image/png" if name.lower().endswith(".png") else "image/jpeg"
            resp = await self._post(
                client,
                UPLOAD_IMAGE_PATH,
                open_id=open_id,
                files={"image": (name, content, mime)},
            )
            if resp is None:
                return _transport_unknown(publish_id)
            out = _interpret_upload(resp, kind="image_id", stage="image")
            if isinstance(out, dict):
                return out
            image_ids.append(out)

        create_resp = await self._post(
            client,
            CREATE_IMAGE_TEXT_PATH,
            open_id=open_id,
            json_body={"image_ids": image_ids, "text": text},
        )
        if create_resp is None:
            return _transport_unknown(publish_id)
        return self._interpret_create(create_resp, publish_id=publish_id)

    # ---- HTTP / 响应解释 ---------------------------------------------

    async def _post(
        self,
        client: httpx.AsyncClient,
        path: str,
        *,
        open_id: str,
        files: Any = None,
        json_body: Any = None,
    ) -> httpx.Response | None:
        """POST 到白名单域名；传输层异常返回 ``None``（调用方判 ``unknown``）。"""
        url = urljoin(self._base_url + "/", path.lstrip("/"))
        _ensure_allowed_url(url)
        headers: dict[str, str] = {"access-token": _secret(self._token)}
        try:
            return await client.post(
                url,
                params={"open_id": open_id} if open_id else None,
                headers=headers,
                json=json_body,
                files=files,
                follow_redirects=False,
            )
        except httpx.HTTPError as exc:
            log.warning(
                "抖音官方接口请求结果未知（不重发，需确认）",
                extra=log_extra(
                    event_name="distribution.publish.official_unknown",
                    operation_id=path,
                    error_type=type(exc).__name__,
                ),
            )
            return None

    def _interpret_create(
        self, response: httpx.Response, *, publish_id: str
    ) -> dict[str, Any]:
        status = response.status_code
        if 200 <= status < 300:
            data = _data_of(response)
            item_id = _str(data.get("item_id")) or _str(data.get("aweme_id"))
            if not item_id:
                log.warning(
                    "抖音创建接口返回 2xx 但缺作品 ID，按 unknown 处理",
                    extra=log_extra(
                        event_name="distribution.publish.no_external_id",
                        operation_id=publish_id,
                    ),
                )
                return _outcome("unknown", error_code="missing_external_id")
            # 公开可见性未核验：不伪造 published_url，由展示层显示 unverified
            return _outcome("confirmed", external_publish_id=item_id)
        if status in {401, 403}:
            return _outcome("failed", error_code=f"platform_unauthorized:{status}")
        if status in _REJECT_STATUSES:
            data = _data_of(response)
            return _outcome(
                "rejected",
                error_code=_str(data.get("error_code")) or f"rejected:{status}",
            )
        if status >= 500:
            return _outcome("unknown", error_code=f"platform_{status}")
        return _outcome("failed", error_code=f"platform_{status}")


def _ensure_allowed_url(url: str) -> None:
    """只允许 https://open.douyin.com（防配置/拼接把凭据带到第三方域）。"""
    parsed = urlparse(url)
    if parsed.scheme != "https" or (parsed.hostname or "").lower() != _ALLOWED_HOST:
        raise ValidationError(
            message="抖音官方直连接口只允许访问 open.douyin.com",
            reason=ReasonCode.VALIDATION_FAILED,
        )


def _interpret_upload(
    response: httpx.Response, *, kind: str, stage: str
) -> str | dict[str, Any]:
    """解释上传类响应：成功返回平台素材 ID（str），失败返回 outcome dict。"""
    status = response.status_code
    if 200 <= status < 300:
        data = _data_of(response)
        nested = data.get("video" if kind == "video_id" else "image")
        value = None
        if isinstance(nested, dict):
            value = _str(nested.get(kind)) or _str(nested.get("id"))
        if not value:
            value = _str(data.get(kind)) or _str(data.get("id"))
        if not value:
            return _outcome("unknown", error_code=f"missing_{kind}")
        return value
    if status in {401, 403}:
        return _outcome("failed", error_code=f"platform_unauthorized:{status}")
    if status in _REJECT_STATUSES:
        data = _data_of(response)
        return _outcome(
            "rejected",
            error_code=_str(data.get("error_code")) or f"rejected:{status}",
        )
    if status >= 500:
        return _outcome("unknown", error_code=f"platform_{status}")
    log.warning(
        "抖音素材上传失败",
        extra=log_extra(
            event_name="distribution.publish.official_upload_failed",
            operation_id=stage,
            error_type=f"http_{status}",
        ),
    )
    return _outcome("failed", error_code=f"platform_{status}")


def _transport_unknown(publish_id: str) -> dict[str, Any]:
    log.warning(
        "抖音官方接口传输异常：结果未知（不重发，需确认）",
        extra=log_extra(
            event_name="distribution.publish.unknown",
            operation_id=publish_id,
            error_type="transport_error",
        ),
    )
    return _outcome("unknown", error_code="transport_error")


def _data_of(response: httpx.Response) -> dict[str, Any]:
    """抖音开放平台统一信封 ``{data: {...}, extra: {...}}``；兼容裸字段。"""
    try:
        body = response.json()
    except ValueError:
        return {}
    if not isinstance(body, dict):
        return {}
    data = body.get("data")
    if isinstance(data, dict):
        out = dict(data)
        # error_code 常在顶层或 data 内
        for key in ("error_code", "description"):
            if key not in out and key in body:
                out[key] = body[key]
        return out
    return body


def _caption_text(title: str | None, snapshot: dict[str, Any]) -> str:
    caption = snapshot.get("caption")
    caption = caption if isinstance(caption, dict) else {}
    head = _str(caption.get("title")) or _str(title) or ""
    description = _str(caption.get("description")) or ""
    tags = caption.get("tags") or []
    parts = [p for p in (head, description) if p]
    tag_text = " ".join(
        f"#{str(t).strip().lstrip('#')}" for t in tags if str(t).strip()
    )
    if tag_text:
        parts.append(tag_text)
    return "\n".join(parts)


def _media_item(value: Any, default_name: str) -> tuple[str, bytes] | None:
    """把 loader 给的单条素材规范成 ``(filename, bytes)``；拿不到字节返回 None。"""
    if value is None:
        return None
    if isinstance(value, (bytes, bytearray)):
        return default_name, bytes(value)
    if isinstance(value, dict):
        name = _str(value.get("filename")) or _str(value.get("name")) or default_name
        content = value.get("content")
        if content is None:
            content = value.get("bytes")
        if content is None:
            content = value.get("data")
        if isinstance(content, (bytes, bytearray)):
            return name, bytes(content)
        return None
    return None


def _outcome(
    state: str,
    *,
    external_publish_id: str | None = None,
    published_url: str | None = None,
    error_code: str | None = None,
) -> dict[str, Any]:
    return {
        "outcome_state": state,
        "external_publish_id": external_publish_id,
        "published_url": published_url,
        "error_code": error_code,
    }


def _str(value: Any) -> str | None:
    if value is None or value == "":
        return None
    text = str(value).strip()
    return text or None


def _secret(value: Any) -> str:
    if value is None:
        return ""
    getter = getattr(value, "get_secret_value", None)
    return str(getter() if getter is not None else value).strip()


__all__ = [
    "CREATE_IMAGE_TEXT_PATH",
    "CREATE_VIDEO_PATH",
    "OFFICIAL_DOUYIN_BASE_URL",
    "TASK_NAME_OFFICIAL_PUBLISH",
    "UPLOAD_IMAGE_PATH",
    "UPLOAD_VIDEO_PATH",
    "OfficialDouyinPublishAdapter",
]
