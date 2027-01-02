"""B-briefs：SR 代理 BV ``/ai/briefs/plan`` 脚本规划（契约 §12.2）。

一句话需求 → 多候选脚本 + 审批卡。SR 只做「品牌解析 + 鉴权」，不复制 BV 的
生成逻辑（遵守「不改 BV」），plan 状态存 BV、SR 不落库，纯代理——与 B-studio 同一取舍。
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Request
from pydantic import BaseModel, ConfigDict, Field
from sparkrise.common.auth.capabilities import Capability
from sparkrise.common.contracts.errors import NotFoundError, ReasonCode, ValidationError
from sparkrise.common.db import session_scope
from sparkrise.modules.asset.api.routes.shared import (
    current_scope,
    engine_of,
    idempotency_key,
)

router = APIRouter(prefix="/api/v1/production", tags=["production"])


class CreateBriefPlanRequest(BaseModel):
    """B-briefs 提交：一句话需求 → 多候选脚本 + 审批卡。"""

    model_config = ConfigDict(extra="forbid")

    brand_id: str = Field(min_length=1, max_length=150)
    brief: str = Field(min_length=1, max_length=4000)
    n: int = Field(default=3, ge=1, le=5)
    platform: str | None = Field(default=None, max_length=32)
    duration_sec: float | None = Field(default=None, gt=0, le=600)
    #: 限定素材范围（BV 素材 UID，``ast_<sha256[:32]>``）；不给 = 该品牌全部已入库素材。
    asset_uids: list[str] | None = Field(default=None, max_length=500)
    command_id: str | None = Field(default=None, max_length=1024)


class BriefPlanView(BaseModel):
    """B-briefs 受理 / 轮询视图（``card``/``candidates`` 原样透传）。"""

    model_config = ConfigDict(extra="forbid")

    plan_id: str
    brand_id: str | None = None
    request_id: str | None = None
    status: str | None = None
    card: dict[str, Any] | None = None
    candidates: list[Any] = Field(default_factory=list)
    error_code: str | None = None
    error_message: str | None = None
    retryable: bool | None = None
    created_at: str | None = None
    updated_at: str | None = None


async def _bv_brand_id(db: Any, tenant_id: str, brand_id: str) -> str:
    from sparkrise.modules.asset.application.brandvault_sync import resolve_bv_brand_id

    bv_brand_id = await resolve_bv_brand_id(db, tenant_id=tenant_id, brand_id=brand_id)
    if not bv_brand_id:
        raise NotFoundError(message="品牌尚未同步到 BrandVault，无法生成脚本规划")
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


def _plan_view(result: dict[str, Any], fallback_plan_id: str = "") -> BriefPlanView:
    return BriefPlanView(
        plan_id=str(result.get("plan_id") or fallback_plan_id),
        brand_id=result.get("brand_id"),
        request_id=result.get("request_id"),
        status=result.get("status"),
        card=result.get("card"),
        candidates=result.get("candidates") or [],
        error_code=result.get("error_code"),
        error_message=result.get("error_message"),
        retryable=result.get("retryable"),
        created_at=result.get("created_at"),
        updated_at=result.get("updated_at"),
    )


@router.post("/brief-plans", response_model=BriefPlanView, status_code=202)
async def submit_brief_plan(body: CreateBriefPlanRequest, request: Request) -> BriefPlanView:
    """B-briefs 提交：解析品牌后代理 BV ``/ai/briefs/plan``（202）。"""
    scope = current_scope(request)
    scope.require(Capability.CONTENT_EDIT)
    idempotency_key(request, body.command_id)

    async with session_scope(engine_of(request)) as db:
        bv_brand_id = await _bv_brand_id(db, scope.tenant_id, body.brand_id)
        await db.commit()

    payload: dict[str, Any] = {
        "brand_id": bv_brand_id,
        "request_id": body.command_id or None,
        "brief": body.brief,
        "n": body.n,
    }
    if body.platform:
        payload["platform"] = body.platform
    if body.duration_sec is not None:
        payload["duration_sec"] = body.duration_sec
    if body.asset_uids:
        payload["asset_uids"] = body.asset_uids
    result = await _client().submit_plan(payload)
    return _plan_view(result)


@router.get("/brief-plans/{plan_id}", response_model=BriefPlanView)
async def get_brief_plan(plan_id: str, request: Request) -> BriefPlanView:
    """B-briefs 轮询：代理 BV ``GET /ai/briefs/plan/{plan_id}``。"""
    scope = current_scope(request)
    scope.require(Capability.CONTENT_EDIT)
    result = await _client().get_plan(plan_id)
    return _plan_view(result, fallback_plan_id=plan_id)
