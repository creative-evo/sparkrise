"""brandvault AI 服务客户端（镜头级入库 / 检索 / 实拍混剪出片）。

brandvault 是内网独立服务（``content-marketing-agent`` 仓库），接口契约见其
``docs/openapi.json`` 与 ``docs/sparkrise-integration.md``。本模块只做三件事：
协议（Bearer 鉴权、JSON）、超时、**错误分类**——调用方只需关心「能不能重试」。

## 错误映射（brandvault 错误体：``{"error_code", "message", "retryable"}``）

| brandvault | 抛什么 | 重试 |
| --- | --- | --- |
| 422 ``E5010`` 素材不能用于出片（无授权 / 渠道不符 / 禁用词 / 检索不到） | ``ValidationError``（422，原文 message） | 否 |
| 400 ``E5001`` / 409 ``E5003`` / 422 ``E5004`` | ``ValidationError``（422） | 否 |
| 404 ``E5002`` | ``NotFoundError`` | 否 |
| 401 ``E5008`` | ``DependencyUnavailableError``（POLICY_MISSING：令牌配错） | 否（修配置） |
| 5xx / ``E5006`` / 网络错误 / 超时 | ``DependencyUnavailableError``（DEPENDENCY_TIMEOUT） | 是 |

brandvault 的 message 已是面向用户的中文，**原样透传**；不回显请求体、不记 URL。

## 启用条件

``brandvault_base_url`` 与 ``brandvault_api_token`` 都非空才算配置；
:func:`brandvault_config_problem` 返回 None 即可用。
"""

from __future__ import annotations

import os
import tempfile
from typing import Any

import httpx

from sparkrise.common.config.settings import Settings
from sparkrise.common.contracts.errors import (
    DependencyUnavailableError,
    NotFoundError,
    ReasonCode,
    ValidationError,
)
from sparkrise.common.observability.logging import get_logger, log_extra
from sparkrise.common.secrets import secret_value as _secret

log = get_logger("common.providers.brandvault")

#: 成片下载上限（与对象存储单对象上限一致）
MAX_DOWNLOAD_BYTES = 512 * 1024 * 1024


def _safe_segment(value: str, name: str) -> str:
    """路径段 ID 白名单（66 §23.3）：拒绝斜线、点段、查询串与编码分隔符。

    所有来自持久化映射的远端 ID 拼进路径前必须经过这里——否则 ``../`` 或
    ``?x=`` 能把请求引到别的远端接口。
    """
    text = str(value or "")
    if not text or "/" in text or "\\" in text or "?" in text or "#" in text:
        raise ValidationError(message=f"非法的 {name}", reason=ReasonCode.VALIDATION_FAILED,
                              http_status=422)
    if text in (".", "..") or "%2f" in text.lower() or "%2e" in text.lower() or "%3f" in text.lower():
        raise ValidationError(message=f"非法的 {name}", reason=ReasonCode.VALIDATION_FAILED,
                              http_status=422)
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in text):
        raise ValidationError(message=f"非法的 {name}", reason=ReasonCode.VALIDATION_FAILED,
                              http_status=422)
    return text


def brandvault_config_problem(settings: Settings) -> str | None:
    """配置是否齐全；返回缺什么（不含任何密钥值），齐全返回 None。"""
    if not (getattr(settings, "brandvault_base_url", "") or "").strip():
        return "brandvault_base_url 未配置"
    if not _secret(getattr(settings, "brandvault_api_token", None)):
        return "brandvault_api_token 未配置"
    return None


class BrandvaultClient:
    """无状态：每次调用自建 AsyncClient（与 ``openai_compatible`` 同一取舍）。"""

    def __init__(self, settings: Settings, *, transport: httpx.AsyncBaseTransport | None = None) -> None:
        problem = brandvault_config_problem(settings)
        if problem:
            raise DependencyUnavailableError(message=f"brandvault 未配置：{problem}",
                                             reason=ReasonCode.POLICY_MISSING)
        self._base = settings.brandvault_base_url.strip().rstrip("/")
        self._token = _secret(settings.brandvault_api_token)
        self._timeout = float(settings.brandvault_timeout_seconds)
        self._transport = transport
        self._verify = bool(getattr(settings, "brandvault_verify_ssl", True))
        self._ca_bundle = str(getattr(settings, "brandvault_ca_bundle", "") or "").strip()
        self._download_prefix = getattr(settings, "brandvault_download_prefix", "")

    def _client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            base_url=self._base, timeout=httpx.Timeout(self._timeout), transport=self._transport,
            headers={"Authorization": f"Bearer {self._token}"}, follow_redirects=False,
            verify=self._ca_bundle or self._verify,
        )

    async def _request(self, method: str, path: str, *, json: Any = None) -> dict[str, Any]:
        from sparkrise.common.observability.signals import brandvault_request

        op = _operation_of(method, path)
        try:
            async with self._client() as client:
                resp = await client.request(method, path, json=json)
        except httpx.HTTPError as exc:
            brandvault_request(op, "unknown")
            raise DependencyUnavailableError(
                message=f"AI 服务暂时不可用（{type(exc).__name__}）", reason=ReasonCode.DEPENDENCY_TIMEOUT,
            ) from exc
        try:
            result = _parse(resp, path)
        except Exception:
            brandvault_request(op, "error")
            raise
        brandvault_request(op, "ok")
        return result

    # ------------------------------------------------------------ 品牌 / 入库
    async def health(self) -> dict[str, Any]:
        """B00：健康检查。无业务鉴权依赖，且不在 BV OpenAPI 内（66 §23.1）。"""
        return await self._request("GET", "/healthz")

    async def upsert_brand(self, brand: dict[str, Any]) -> dict[str, Any]:
        return await self._request("POST", "/ai/brands", json=brand)

    async def ingest(self, body: dict[str, Any]) -> dict[str, Any]:
        return await self._request("POST", "/ai/assets/ingest", json=body)

    async def get_task(self, task_id: str) -> dict[str, Any]:
        return await self._request("GET", f"/ai/tasks/{_safe_segment(task_id, 'task_id')}")

    async def get_asset(self, asset_uid: str) -> dict[str, Any]:
        return await self._request("GET", f"/ai/assets/{_safe_segment(asset_uid, 'asset_uid')}")

    async def get_shotcards(self, asset_uid: str) -> dict[str, Any]:
        """镜头卡（供脚本生成用的镜头描述）。``asset_uid`` 是 BV 素材 UID（``ast_<sha256[:32]>``）。"""
        return await self._request("GET", f"/ai/assets/{_safe_segment(asset_uid, 'asset_uid')}/shotcards")

    # ------------------------------------------------------------ 检索
    async def search(self, body: dict[str, Any]) -> dict[str, Any]:
        return await self._request("POST", "/ai/search", json=body)

    # ------------------------------------------------------------ 合规
    async def check_compliance(self, body: dict[str, Any]) -> dict[str, Any]:
        """B06：同步基础规则检查。200 带 violations 仍须进入 SR 正式审核。"""
        return await self._request("POST", "/ai/compliance/check", json=body)

    # ------------------------------------------------------------ 出片
    async def submit_edit(self, body: dict[str, Any]) -> dict[str, Any]:
        return await self._request("POST", "/ai/edits", json=body)

    async def get_edit(self, edit_id: str) -> dict[str, Any]:
        return await self._request("GET", f"/ai/edits/{_safe_segment(edit_id, 'edit_id')}")

    async def submit_batch(self, body: dict[str, Any]) -> dict[str, Any]:
        """B11：批量变体（可选）。会直接提交变体，无预览后确认步骤。"""
        return await self._request("POST", "/ai/edit-batches", json=body)

    async def get_batch(self, batch_id: str) -> dict[str, Any]:
        """B12：批次查询。无统一 status，按 variants 逐条核对。"""
        return await self._request("GET", f"/ai/edit-batches/{_safe_segment(batch_id, 'batch_id')}")

    # ------------------------------------------------------------ 文生视频（studio）
    async def submit_studio(self, body: dict[str, Any]) -> dict[str, Any]:
        """AI 故事短片（契约 §12）：一句话选题 + 产品资料 + 包装图 → Seedance 文生视频。

        202 受理后轮询 ``get_studio``；request_id 幂等。"""
        return await self._request("POST", "/ai/studio", json=body)

    async def get_studio(self, job_id: str) -> dict[str, Any]:
        """AI 短片任务状态轮询。``stage``/``status``/``output`` 原样透传。"""
        return await self._request("GET", f"/ai/studio/{_safe_segment(job_id, 'job_id')}")

    async def resume_studio(self, job_id: str, body: dict[str, Any] | None = None) -> dict[str, Any]:
        """门禁（``needs_human``/``failed``）确认后继续 / 调高预算（契约 §12.1）。"""
        return await self._request("POST", f"/ai/studio/{_safe_segment(job_id, 'job_id')}/resume",
                                   json=body or {})

    async def download_studio_video(self, job_id: str) -> str:
        """下载短片成片 mp4 到临时文件（返回路径，调用方负责删除）。"""
        return await self._download(job_id, "studio", "video", "bv-studio-", ".mp4")

    async def download_studio_keyframes(self, job_id: str) -> str:
        """下载关键帧拼图 jpg 到临时文件（返回路径，调用方负责删除）。"""
        return await self._download(job_id, "studio", "keyframes", "bv-kf-", ".jpg")

    async def download_studio_subtitles(self, job_id: str) -> str | None:
        """下载短片字幕 srt；无字幕（404）返回 None。"""
        try:
            return await self._download(job_id, "studio", "subtitles", "bv-srt-", ".srt")
        except NotFoundError:
            return None

    # ------------------------------------------------------------ 脚本规划（briefs/plan）
    async def submit_plan(self, body: dict[str, Any]) -> dict[str, Any]:
        """一句话需求 → 多候选脚本 + 审批卡（契约 §12.2）。202 后轮询 ``get_plan``。"""
        return await self._request("POST", "/ai/briefs/plan", json=body)

    async def get_plan(self, plan_id: str) -> dict[str, Any]:
        """脚本规划结果轮询。``card``/``candidates`` 原样透传。"""
        return await self._request("GET", f"/ai/briefs/plan/{_safe_segment(plan_id, 'plan_id')}")

    async def download_edit_video(self, edit_id: str) -> str:
        """B09：流式下载成片到临时文件，返回路径（调用方负责删除）。

        brandvault 用本地存储时直接回文件；用 OSS 时 307 到签名 URL——
        跟随一次受控重定向（校验 HTTPS 与主机，不再带我们的令牌）。
        """
        return await self._download(edit_id, "edits", "video", "bv-edit-", ".mp4")

    async def download_edit_subtitles(self, edit_id: str) -> str | None:
        """B10：下载字幕 srt；无字幕（404）返回 None（66 §23.2：404 表示无字幕）。

        注意：``subtitles_object_key`` 已声明存在却取不到时，调用方待核而非当作无需字幕。
        """
        try:
            return await self._download(edit_id, "edits", "subtitles", "bv-srt-", ".srt")
        except NotFoundError:
            return None

    async def _download(self, resource_id: str, base: str, kind: str, prefix: str, suffix: str) -> str:
        resource_id = _safe_segment(resource_id, f"{base}_id")
        url = f"/ai/{base}/{resource_id}/{kind}"
        fd, path = tempfile.mkstemp(prefix=prefix, suffix=suffix)
        os.close(fd)
        ok = False
        try:
            async with self._client() as client:
                async with client.stream("GET", url) as resp:
                    if resp.status_code == 307 and resp.headers.get("location"):
                        target = resp.headers["location"]
                        _check_redirect_target(target, self._download_prefix)
                        async with httpx.AsyncClient(timeout=httpx.Timeout(self._timeout),
                                                     transport=self._transport,
                                                     follow_redirects=False) as plain, \
                                plain.stream("GET", target) as redirected:
                            await _save(redirected, path, url)
                    else:
                        await _save(resp, path, url)
            ok = True
            return path
        except httpx.HTTPError as exc:
            raise DependencyUnavailableError(
                message=f"成片下载失败（{type(exc).__name__}）", reason=ReasonCode.DEPENDENCY_TIMEOUT,
            ) from exc
        finally:
            if not ok and os.path.exists(path):
                os.unlink(path)


def _check_redirect_target(target: str, prefix: str = "") -> None:
    """Only one 307 to the provisioned HTTPS bucket and directory is permitted."""
    from urllib.parse import urlsplit, unquote
    from ipaddress import ip_address

    try:
        dest, allowed = urlsplit(target), urlsplit(prefix)
        path = unquote(dest.path, errors="strict")
        if (dest.scheme == allowed.scheme == "https" and dest.hostname
                and dest.hostname == allowed.hostname and dest.port in (None, 443)
                and allowed.port in (None, 443) and not dest.username and not dest.password
                and not dest.fragment and not allowed.query and not allowed.fragment
                and allowed.path.endswith("/") and path.startswith(allowed.path)
                and len(path) > len(allowed.path) and "%" not in path and chr(92) not in path
                and not set(path.split("/")).intersection({".", ".."})
                and "." in dest.hostname and not dest.hostname.endswith((".local", ".localhost"))):
            try:
                ip_address(dest.hostname)
            except ValueError:
                return
    except (ValueError, UnicodeError):
        pass
    raise ValidationError(message="未获准的成片下载地址",
                          reason=ReasonCode.VALIDATION_FAILED, http_status=422)


async def _save(resp: httpx.Response, path: str, path_for_log: str) -> None:
    if resp.status_code != 200:
        await resp.aread()
        _parse(resp, path_for_log)  # 统一错误分类；非 2xx 一定抛
        raise DependencyUnavailableError(message=f"成片下载返回 {resp.status_code}",
                                         reason=ReasonCode.DEPENDENCY_TIMEOUT)
    total = 0
    with open(path, "wb") as fh:
        async for block in resp.aiter_bytes(1 << 20):
            total += len(block)
            if total > MAX_DOWNLOAD_BYTES:
                raise ValidationError(message="成片超过 512 MiB 上限", reason=ReasonCode.VALIDATION_FAILED,
                                      http_status=422)
            fh.write(block)
    if total == 0:
        raise DependencyUnavailableError(message="成片为空文件，拒绝按成功处理",
                                         reason=ReasonCode.VALIDATION_FAILED)


def _operation_of(method: str, path: str) -> str:
    """把 (method, path) 映射成 66 监控用的有限操作名（不含 ID）。"""
    p = path.rstrip("/")
    if p == "/healthz":
        return "health"
    if p == "/ai/brands":
        return "upsert_brand"
    if p == "/ai/assets/ingest":
        return "ingest"
    if p.startswith("/ai/tasks/"):
        return "get_task"
    if p.startswith("/ai/assets/"):
        if p.endswith("/shotcards"):
            return "get_shotcards"
        return "get_asset"
    if p == "/ai/search":
        return "search"
    if p == "/ai/compliance/check":
        return "check_compliance"
    if p == "/ai/edits":
        return "submit_edit"
    if p.endswith("/subtitles"):
        return "download_subtitles"
    if p.endswith("/video"):
        return "download_video"
    if p.startswith("/ai/edits/"):
        return "get_edit"
    if p == "/ai/edit-batches":
        return "submit_batch"
    if p.startswith("/ai/edit-batches/"):
        return "get_batch"
    if p == "/ai/studio":
        return "submit_studio"
    if p.endswith("/resume"):
        return "resume_studio"
    if p.endswith("/keyframes"):
        return "download_keyframes"
    if p.startswith("/ai/studio/"):
        return "get_studio"
    if p == "/ai/briefs/plan":
        return "submit_plan"
    if p.startswith("/ai/briefs/plan/"):
        return "get_plan"
    return "other"


def _parse(resp: httpx.Response, path: str) -> dict[str, Any]:
    try:
        body = resp.json()
    except ValueError:
        body = None
    if 200 <= resp.status_code < 300:
        if not isinstance(body, dict):
            raise DependencyUnavailableError(message="AI 服务返回的不是 JSON 对象",
                                             reason=ReasonCode.VALIDATION_FAILED)
        return body
    code = str((body or {}).get("error_code") or "") if isinstance(body, dict) else ""
    msg = str((body or {}).get("message") or "") if isinstance(body, dict) else ""
    retryable = bool((body or {}).get("retryable")) if isinstance(body, dict) else False
    log.warning(
        "brandvault 调用失败",
        extra=log_extra(event_name="brandvault.call.failed", http_status=resp.status_code,
                        error_type=code or "http_error", safe_reason=path.split("?")[0][:80]),
    )
    if resp.status_code == 401:
        raise DependencyUnavailableError(message="AI 服务鉴权失败（brandvault_api_token 配置错误）",
                                         reason=ReasonCode.POLICY_MISSING)
    if resp.status_code == 404:
        raise NotFoundError(message=msg or "AI 服务中不存在该对象")
    if resp.status_code >= 500 or retryable or code == "E5006":
        raise DependencyUnavailableError(message=msg or f"AI 服务暂时不可用（HTTP {resp.status_code}）",
                                         reason=ReasonCode.DEPENDENCY_TIMEOUT)
    raise ValidationError(message=msg or f"AI 服务拒绝了请求（HTTP {resp.status_code}）",
                          reason=ReasonCode.VALIDATION_FAILED, http_status=422)


__all__ = ["BrandvaultClient", "MAX_DOWNLOAD_BYTES", "brandvault_config_problem"]
