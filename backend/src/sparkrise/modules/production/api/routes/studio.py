"""B-studio：SR 代理 BV ``/ai/studio`` 文生视频（契约 §12）。

一句话选题 + 产品资料 + 包装图 → Seedance 文生视频。SR 只做「品牌解析 +
包装图预签名 + 鉴权」，不复制 BV 的生成逻辑（遵守「不改 BV」）。job 状态存 BV，
SR 不落库，纯代理。

包装图（方案2）：用户把包装图上传到 SR 对象存储（AS-08/AS-09），拿到的
``object_id`` 经清单解析出 object_key，再用 ``presign_get_internal`` 签一个
brandvault 可达的 URL（走 OSS internal 端点，已在 BV 白名单）。
"""

from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import text

from sparkrise.common.auth.capabilities import Capability
from sparkrise.common.contracts.errors import NotFoundError, ReasonCode, ValidationError
from sparkrise.common.db import session_scope
from sparkrise.modules.asset.api.routes.shared import (
    current_scope,
    engine_of,
    idempotency_key,
    storage_of,
)
from sparkrise.modules.asset.infrastructure.persistence.repositories import (
    ObjectManifestRepository,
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
    command_id: str | None = Field(default=None, max_length=128)


class StudioJobView(BaseModel):
    """B-studio 受理 / 轮询视图（``stage``/``status``/``output`` 原样透传）。"""

    model_config = ConfigDict(extra="forbid")

    job_id: str
    brand_id: str | None = None
    status: str | None = None
    stage: str | None = None
    progress: int | None = None
    output: dict[str, Any] | None = None
    error_code: str | None = None
    error_message: str | None = None


async def _bv_brand_id(db: Any, tenant_id: str, brand_id: str) -> str:
    from sparkrise.common.config.settings import get_settings

    settings = get_settings()
    namespace = str(getattr(settings, "brandvault_namespace_id", "") or "")
    row = (
        await db.execute(
            text(
                "SELECT bv_brand_id FROM asset_bv_brand_binding "
                "WHERE tenant_id = :t AND brand_id = :b "
                "AND (:ns = '' OR namespace_id = :ns) "
                "ORDER BY revision DESC LIMIT 1"
            ),
            {"t": tenant_id, "b": brand_id, "ns": namespace},
        )
    ).mappings().first()
    if not row or not row.get("bv_brand_id"):
        raise NotFoundError(message="品牌尚未同步到 BrandVault，无法生成")
    return str(row["bv_brand_id"])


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


async def _packshot_url(db: Any, request: Request, tenant_id: str, object_id: str) -> str:
    """包装图 object_id → brandvault 可达的预签名 GET URL。"""
    from sparkrise.common.config.settings import get_settings
    from sparkrise.modules.asset.application.object_location import select_storage

    settings = get_settings()
    manifests = ObjectManifestRepository()
    manifest = await manifests.get(db, tenant_id=tenant_id, object_id=object_id)
    if not manifest or manifest["status"] != "active":
        raise NotFoundError(message="包装图对象不存在或尚未就绪")
    location = await manifests.location(db, manifest=manifest)
    storage = select_storage(
        settings, manifest["bucket_alias"], location, default=storage_of(request)
    )
    signed = await storage.presign_get_internal(
        bucket=str(manifest["bucket_alias"]),
        object_key=str(manifest["object_key"]),
        ttl_seconds=_PACKSHOT_TTL_SECONDS,
    )
    return signed.url


def _job_view(result: dict[str, Any]) -> StudioJobView:
    return StudioJobView(
        job_id=str(result.get("job_id") or ""),
        brand_id=result.get("brand_id"),
        status=result.get("status"),
        stage=result.get("stage"),
        progress=result.get("progress"),
        output=result.get("output"),
        error_code=result.get("error_code"),
        error_message=result.get("error_message"),
    )


@router.post("/studio-jobs", response_model=StudioJobView, status_code=202)
async def submit_studio_job(body: CreateStudioJobRequest, request: Request) -> StudioJobView:
    """B-studio 提交：解析品牌 + 包装图预签名后代理 BV ``/ai/studio``。"""
    scope = current_scope(request)
    scope.require(Capability.CONTENT_EDIT)
    idempotency_key(request, body.command_id)

    async with session_scope(engine_of(request)) as db:
        bv_brand_id = await _bv_brand_id(db, scope.tenant_id, body.brand_id)
        packshot_url = await _packshot_url(db, request, scope.tenant_id, body.packshot_object_id)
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
    result = await _client().submit_studio(payload)
    return _job_view(result)


@router.get("/studio-jobs/{job_id}", response_model=StudioJobView)
async def get_studio_job(job_id: str, request: Request) -> StudioJobView:
    """B-studio 轮询：代理 BV ``GET /ai/studio/{job_id}``。"""
    scope = current_scope(request)
    scope.require(Capability.CONTENT_EDIT)
    result = await _client().get_studio(job_id)
    return _job_view(result)
