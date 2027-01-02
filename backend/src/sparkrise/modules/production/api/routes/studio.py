"""B-studio：SR 代理 BV ``/ai/studio`` 文生视频（契约 §12）。

一句话选题 + 产品资料 + 包装图 → Seedance 文生视频。SR 只做「品牌解析 +
包装图预签名 + 鉴权」，不复制 BV 的生成逻辑（遵守「不改 BV」）。job 状态存 BV，
SR 不落库，纯代理。

包装图（方案2）：用户把包装图上传到 SR 对象存储（AS-08/AS-09），拿到的
``object_id`` 经清单解析出 object_key，再用 ``presign_get_internal`` 签一个
brandvault 可达的 URL（走 OSS internal 端点，已在 BV 白名单）。
"""

from __future__ import annotations

import os
from typing import Any, Literal

from fastapi import APIRouter, Request, Response
from pydantic import BaseModel, ConfigDict, Field
from sparkrise.common.auth.capabilities import Capability
from sparkrise.common.contracts.errors import NotFoundError, ReasonCode, ValidationError
from sparkrise.common.db import session_scope
from sparkrise.modules.asset.api.routes.shared import (
    current_scope,
    engine_of,
    idempotency_key,
    storage_of,
)

router = APIRouter(prefix="/api/v1/production", tags=["production"])

#: 包装图预签名 TTL（秒）：够 BV 在后台任务里下载一次包装图。
_PACKSHOT_TTL_SECONDS = 600


class CreateStudioJobRequest(BaseModel):
    """B-studio 提交：一句话选题 + 产品资料 + 包装图 → Seedance 文生视频。"""

    model_config = ConfigDict(extra="forbid")

    brand_id: str = Field(min_length=1, max_length=150)
    topic: str = Field(min_length=1, max_length=200)
    product_doc_text: str = Field(min_length=1, max_length=50_000)
    #: SR 对象存储里已就绪（AS-09 完成）的包装图 object_id，服务端解析出 object_key 签 URL。
    packshot_object_id: str = Field(min_length=1, max_length=150)
    duration_sec: Literal[15, 30, 60]
    resolution: Literal["720p", "1080p"] = "720p"
    video_model: Literal["seedance-2.6", "seedance-2.6-flash"] = "seedance-2.6"
    max_video_tokens: int = Field(default=500_000, gt=0, le=2_000_000)
    #: 人工门禁：跑到这一步就停（needs_human），确认后调 resume 继续（建议 keyframes）。
    stop_after: Literal["facts", "refs", "script", "keyframes", "video"] | None = None
    #: 可选参考视频（SR 对象存储 object_id，≤3），服务端逐个签 URL 转成 BV ``ref_urls``。
    ref_object_ids: list[str] = Field(default_factory=list, max_length=3)
    packshot_rotate: Literal[0, 90, 180, 270] = 0
    extra: str | None = Field(default=None, max_length=2000)
    command_id: str | None = Field(default=None, max_length=128)


class ResumeStudioJobRequest(BaseModel):
    """B-studio resume：门禁确认后继续 / 调高预算（``stop_after``/``max_video_tokens`` 均可省）。"""

    model_config = ConfigDict(extra="forbid")

    stop_after: Literal["facts", "refs", "script", "keyframes", "video"] | None = None
    max_video_tokens: int | None = Field(default=None, gt=0, le=2_000_000)


class StudioJobView(BaseModel):
    """B-studio 受理 / 轮询视图：对齐 BV ``StudioOut`` 全字段透传。

    前端要走「门禁 → 看关键帧 → resume → 下载」必须看得到 ``needs_human``、
    预算（``estimated``/``spent``）、质检 ``qa`` 与出片凭证 ``manifest``。
    """

    model_config = ConfigDict(extra="forbid")

    job_id: str
    brand_id: str | None = None
    request_id: str | None = None
    status: str | None = None
    stage: str | None = None
    progress: int | None = None
    duration_sec: int | None = None
    resolution: str | None = None
    video_model: str | None = None
    video_model_id: str | None = None
    max_video_tokens: int | None = None
    estimated_video_tokens: int | None = None
    spent_video_tokens: int | None = None
    script_duration_sec: float | None = None
    needs_human: str | None = None
    script_problems: list[str] | None = None
    qa: dict[str, Any] | None = None
    manifest: dict[str, Any] | None = None
    output: dict[str, Any] | None = None
    error_code: str | None = None
    error_message: str | None = None
    retryable: bool | None = None
    created_at: str | None = None
    updated_at: str | None = None


async def _bv_brand_id(db: Any, tenant_id: str, brand_id: str) -> str:
    from sparkrise.modules.asset.application.brandvault_sync import resolve_bv_brand_id

    bv_brand_id = await resolve_bv_brand_id(db, tenant_id=tenant_id, brand_id=brand_id)
    if not bv_brand_id:
        raise NotFoundError(message="品牌尚未同步到 BrandVault，无法生成")
    return bv_brand_id


def _client():
    from sparkrise.common.config.settings import get_settings
    from sparkrise.common.providers.brandvault import BrandvaultClient, brandvault_config_problem

    settings = get_settings()
    problem = brandvault_config_problem(settings)
    if problem is not None:
        raise ValidationError(
            message=f"brandvault 未配置（{problem}）", reason=ReasonCode.POLICY_MISSING
        )
    return BrandvaultClient(settings)


async def _presign_asset_url(
    db: Any, request: Request, tenant_id: str, object_id: str, missing_message: str
) -> str:
    """SR 对象存储 object_id → brandvault 可达的预签名 GET URL（包装图/参考视频通用）。"""
    from sparkrise.common.config.settings import get_settings
    from sparkrise.modules.asset.application.artifact_access import (
        presign_object_internal_get,
    )

    return await presign_object_internal_get(
        db,
        get_settings(),
        tenant_id=tenant_id,
        object_id=object_id,
        default_storage=storage_of(request),
        ttl_seconds=_PACKSHOT_TTL_SECONDS,
        missing_message=missing_message,
    )


def _job_view(result: dict[str, Any]) -> StudioJobView:
    return StudioJobView(
        job_id=str(result.get("job_id") or ""),
        brand_id=result.get("brand_id"),
        request_id=result.get("request_id"),
        status=result.get("status"),
        stage=result.get("stage"),
        progress=result.get("progress"),
        duration_sec=result.get("duration_sec"),
        resolution=result.get("resolution"),
        video_model=result.get("video_model"),
        video_model_id=result.get("video_model_id"),
        max_video_tokens=result.get("max_video_tokens"),
        estimated_video_tokens=result.get("estimated_video_tokens"),
        spent_video_tokens=result.get("spent_video_tokens"),
        script_duration_sec=result.get("script_duration_sec"),
        needs_human=result.get("needs_human"),
        script_problems=result.get("script_problems"),
        qa=result.get("qa"),
        manifest=result.get("manifest"),
        output=result.get("output"),
        error_code=result.get("error_code"),
        error_message=result.get("error_message"),
        retryable=result.get("retryable"),
        created_at=result.get("created_at"),
        updated_at=result.get("updated_at"),
    )


@router.post("/studio-jobs", response_model=StudioJobView, status_code=202)
async def submit_studio_job(body: CreateStudioJobRequest, request: Request) -> StudioJobView:
    """B-studio 提交：解析品牌 + 包装图预签名后代理 BV ``/ai/studio``。"""
    scope = current_scope(request)
    scope.require(Capability.CONTENT_EDIT)
    idempotency_key(request, body.command_id)

    async with session_scope(engine_of(request)) as db:
        bv_brand_id = await _bv_brand_id(db, scope.tenant_id, body.brand_id)
        packshot_url = await _presign_asset_url(
            db, request, scope.tenant_id, body.packshot_object_id,
            missing_message="包装图对象不存在或尚未就绪",
        )
        ref_urls = [
            await _presign_asset_url(
                db, request, scope.tenant_id, oid,
                missing_message="参考视频对象不存在或尚未就绪",
            )
            for oid in body.ref_object_ids
        ]
        await db.commit()

    payload = {
        "brand_id": bv_brand_id,
        "request_id": body.command_id or None,
        "topic": body.topic,
        "product_doc_text": body.product_doc_text,
        "packshot_url": packshot_url,
        "duration_sec": body.duration_sec,
        "resolution": body.resolution,
        "video_model": body.video_model,
        "max_video_tokens": body.max_video_tokens,
    }
    if body.packshot_rotate:
        payload["packshot_rotate"] = body.packshot_rotate
    if body.stop_after:
        payload["stop_after"] = body.stop_after
    if body.extra:
        payload["extra"] = body.extra
    if ref_urls:
        payload["ref_urls"] = ref_urls
    result = await _client().submit_studio(payload)
    return _job_view(result)


@router.get("/studio-jobs/{job_id}", response_model=StudioJobView)
async def get_studio_job(job_id: str, request: Request) -> StudioJobView:
    """B-studio 轮询：代理 BV ``GET /ai/studio/{job_id}``。"""
    scope = current_scope(request)
    scope.require(Capability.CONTENT_EDIT)
    result = await _client().get_studio(job_id)
    return _job_view(result)


async def _download_response(job_id: str, kind: str, media_type: str) -> Response:
    """下载短片产物到临时文件，读回字节并返回（用后即删）。"""
    client = _client()
    if kind == "video":
        path = await client.download_studio_video(job_id)
    elif kind == "keyframes":
        path = await client.download_studio_keyframes(job_id)
    else:  # subtitles
        path = await client.download_studio_subtitles(job_id)
        if path is None:
            raise NotFoundError(message="该短片没有字幕")
    try:
        with open(path, "rb") as fh:
            data = fh.read()
    finally:
        os.unlink(path)
    return Response(content=data, media_type=media_type)


@router.post("/studio-jobs/{job_id}/resume", response_model=StudioJobView)
async def resume_studio_job(
    job_id: str, body: ResumeStudioJobRequest, request: Request
) -> StudioJobView:
    """B-studio resume：门禁确认后继续 / 调高预算（契约 §12.1）。"""
    scope = current_scope(request)
    scope.require(Capability.CONTENT_EDIT)
    result = await _client().resume_studio(
        job_id, body.model_dump(mode="json", exclude_none=True)
    )
    return _job_view(result)


@router.get("/studio-jobs/{job_id}/video", response_class=Response)
async def download_studio_video(job_id: str, request: Request) -> Response:
    """B-studio 下载成片 mp4（纯代理，不落库）。"""
    scope = current_scope(request)
    scope.require(Capability.CONTENT_EDIT)
    return await _download_response(job_id, "video", "video/mp4")


@router.get("/studio-jobs/{job_id}/keyframes", response_class=Response)
async def download_studio_keyframes(job_id: str, request: Request) -> Response:
    """B-studio 下载关键帧拼图 jpg。"""
    scope = current_scope(request)
    scope.require(Capability.CONTENT_EDIT)
    return await _download_response(job_id, "keyframes", "image/jpeg")


@router.get("/studio-jobs/{job_id}/subtitles", response_class=Response)
async def download_studio_subtitles(job_id: str, request: Request) -> Response:
    """B-studio 下载字幕 srt；无字幕 404。"""
    scope = current_scope(request)
    scope.require(Capability.CONTENT_EDIT)
    return await _download_response(job_id, "subtitles", "application/x-subrip")
