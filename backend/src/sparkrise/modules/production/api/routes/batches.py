"""B11/B12 批量变体出片路由（`66` §2 B11/B12）。

SR 客户入口：一次提交多槽位候选组合，服务端挑出 N 条差异最大的变体，
每条变体是一条普通剪辑（带独立 edit_id）。批量只解决「生成多条变体」，
每条变体仍走各自的确认/采纳（`66` §2：不能一批自动获得发布权）。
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


class CandidateClipIn(BaseModel):
    """槽位的一个候选画面：``chunk_id`` 或 ``asset_uid``（+ 可选区间），二选一。"""

    model_config = ConfigDict(extra="forbid")

    chunk_id: str | None = Field(default=None, max_length=150)
    asset_uid: str | None = Field(default=None, max_length=150)
    start_ts: float | None = Field(default=None, ge=0)
    end_ts: float | None = Field(default=None, gt=0)


class SlotIn(BaseModel):
    """时间线一个槽位：``query`` 或 ``candidates`` 二选一 + 候选字幕。"""

    model_config = ConfigDict(extra="forbid")

    name: str | None = Field(default=None, max_length=40)
    query: str | None = Field(default=None, min_length=1, max_length=200)
    max_candidates: int = Field(default=5, ge=1, le=20)
    candidates: list[CandidateClipIn] | None = Field(default=None)
    captions: list[str] = Field(default_factory=lambda: [""], min_length=1, max_length=10)
    duration_sec: float | None = Field(default=None, gt=0, le=60)


class CreateEditBatchRequest(BaseModel):
    """B11：批量变体提交。``brand_id`` 是 SR 品牌节点，服务端解析出 BV 远端 brand_id。"""

    model_config = ConfigDict(extra="forbid")

    brand_id: str = Field(min_length=1, max_length=150)
    slots: list[SlotIn] = Field(min_length=1, max_length=20)
    variant_count: int = Field(default=10, ge=1, le=100)
    audio_options: list[list[dict[str, Any]]] = Field(default_factory=list)
    channel: str | None = Field(default=None, max_length=64)
    seed: int | None = Field(default=None)
    command_id: str | None = Field(default=None, max_length=1024)


class EditBatchView(BaseModel):
    """B11/B12 响应：对齐 BV ``BatchOut`` 常用字段。

    ``rejected_candidates``（为什么某候选被拒）与 ``status_counts``（各状态计数）
    前端要看得到，否则用户只看到「少了」却不知原因。
    """

    model_config = ConfigDict(extra="forbid")

    batch_id: str
    requested: int | None = None
    generated: int = 0
    shortfall_reason: str | None = None
    pool_sizes: dict[str, Any] | None = None
    rejected_candidates: list[Any] = Field(default_factory=list)
    diversity: dict[str, Any] | None = None
    status_counts: dict[str, Any] | None = None
    variants: list[Any] = Field(default_factory=list)


async def _bv_brand_id(db, tenant_id: str, brand_id: str) -> str:
    from sparkrise.modules.asset.application.brandvault_sync import resolve_bv_brand_id

    bv_brand_id = await resolve_bv_brand_id(db, tenant_id=tenant_id, brand_id=brand_id)
    if not bv_brand_id:
        raise NotFoundError(message="品牌尚未同步到 BrandVault，无法批量出片")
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


@router.post("/edit-batches", response_model=EditBatchView, status_code=202)
async def submit_edit_batch(body: CreateEditBatchRequest, request: Request) -> EditBatchView:
    """B11：批量变体出片（202）。每条变体仍走各自确认/采纳，不自动发布。"""
    scope = current_scope(request)
    scope.require(Capability.CONTENT_EDIT)
    idempotency_key(request, body.command_id)

    async with session_scope(engine_of(request)) as db:
        bv_brand_id = await _bv_brand_id(db, scope.tenant_id, body.brand_id)
        await db.commit()

    payload = {
        "brand_id": bv_brand_id,
        "request_id": body.command_id or None,
        "slots": [s.model_dump(mode="json", exclude_none=True) for s in body.slots],
        "variant_count": body.variant_count,
        "audio_options": body.audio_options,
    }
    if body.channel:
        payload["channel"] = body.channel
    if body.seed is not None:
        payload["seed"] = body.seed
    result = await _client().submit_batch(payload)
    return _batch_view(result)


@router.get("/edit-batches/{batch_id}", response_model=EditBatchView)
async def get_edit_batch(batch_id: str, request: Request) -> EditBatchView:
    """B12：批量查单。按 variants 逐条核对（unsubmitted/failed/done）。"""
    scope = current_scope(request)
    scope.require(Capability.CONTENT_EDIT)
    result = await _client().get_batch(batch_id)
    return _batch_view(result, fallback_batch_id=batch_id)


def _batch_view(result: dict[str, Any], fallback_batch_id: str = "") -> EditBatchView:
    """BV ``BatchOut`` → SR 视图；缺字段给 None/空，不伪造默认成功。"""
    return EditBatchView(
        batch_id=str(result.get("batch_id") or fallback_batch_id),
        requested=result.get("requested"),
        generated=int(result.get("generated") or 0),
        shortfall_reason=result.get("shortfall_reason"),
        pool_sizes=result.get("pool_sizes"),
        rejected_candidates=result.get("rejected_candidates") or [],
        diversity=result.get("diversity"),
        status_counts=result.get("status_counts"),
        variants=result.get("variants") or [],
    )
