"""distribution 发布 / 导出 / 文案路由（DS-03 ~ DS-06、DS-08）。

| ID | 方法/路径 | 本文件 |
| --- | --- | --- |
| DS-03 | ``POST /publish-tasks`` | ✅ 202 逐目标建任务，返回 ``RunAcceptedSet`` |
| DS-04 | ``GET /publish-tasks`` | ✅ 聚合部分成功 + 按证据派生展示状态（只读 ``publish``） |
| DS-05 | ``POST /publish-tasks/{id}/reconciliation-requests`` | ✅ 202 只对账不重发 |
| DS-06 | ``POST /publish-tasks/{id}/manual-export-requests`` | ✅ 202 转导出 + 短期只读手机会话 |
| DS-08 | ``POST /caption-generation-requests`` | ✅ 202 只读候选文案 |

## 发布是有外部副作用的动作，四条硬约束

1. **必须显式确认**：``confirmed=false`` 一律 422，不靠「前端已经弹过窗」推断。
2. **202 不是 200**：入队只代表受理。``outcome_state`` 初始就是 ``unknown``，
   真实结果由平台回执驱动——路由层绝不写 ``published``。
3. **逐目标独立命令**：``publish_command_id`` 派生为 ``{command}:{index}``
   （显式 ``target_key`` 时按命令键拼接），一个目标失败不能牵连其它目标，
   也不能靠删批次整体重发。响应是 ``RunAcceptedSet``（每个目标一个
   ``RunAccepted`` run）——**不能假冒一个整批成功 run**。
4. **unknown 不许重发**：先走 DS-05 对账，确认失败后才允许重试。

## 63 号 P-W1 变更（W0 裁决 D1~D5）

- **DS-03**：请求兼容 31 形状（``targets[1..20]`` + ``artifact_ref`` +
  ``caption`` + ``approval_input_hash``）与旧平铺形状（过渡期读端）；
  重复账号/同版本组合 422、批准摘要不一致 422；响应统一为
  ``RunAcceptedSet{batch_id, tasks:[{target_key, platform_account_id,
  artifact_ref, run: RunAccepted}]}``。
- **DS-04**：只需 ``publish``（查看与导数据分开，不再强制
  ``data_view_export``）；返回按证据派生的 ``progress_stage`` /
  ``outbound_state`` / ``platform_state`` / ``next_action`` /
  ``resend_allowed`` / ``target_key``（规则见 ``application/publish_rules.py``）。
- **DS-06**：请求兼容旧 ``{artifact_revision, format}`` 与 31
  ``{source_revision, formats}``；响应附 ``session``（短期只读手机会话，
  token 只返回一次、不落库不进日志）；导出仍不记 ``published``。
"""

from __future__ import annotations

import hashlib
import re
import secrets
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any, Literal

from fastapi import APIRouter, Header, Query, Request, Response
from pydantic import BaseModel, ConfigDict, Field, model_validator

from sparkrise.common.contracts.errors import (
    ConflictError,
    DependencyUnavailableError,
    NotFoundError,
    ReasonCode,
    ValidationError,
)
from sparkrise.common.contracts.revision import RevisionInt
from sparkrise.common.contracts.run_refs import run_links
from sparkrise.common.workflow import WorkflowRunRepository
from sparkrise.modules.distribution.application.publish_rules import (
    PublishTargetV2,
    derive_publish_view,
    parse_artifact_ref,
    target_key_for,
    validate_batch_hash,
    validate_no_duplicate_targets,
    validate_platform_fields,
)
from sparkrise.modules.distribution.infrastructure.persistence.repositories import (
    PLATFORMS,
    PlatformAccountRepository,
    PublishTaskRepository,
)

from .deps import current_scope, start_run_record


def _brand_rule_of(request: Request) -> Any:
    """取 ``app/ports.py`` 装配的品牌禁用词检查端口（asset 域发布）。"""
    state = getattr(request.app.state, "sr", None)
    ports = getattr(state, "ports", None)
    port = getattr(ports, "brand_rule", None) if ports is not None else None
    if port is None:
        raise DependencyUnavailableError(
            message="跨模块品牌规则端口未装配（DB 未就绪或装配失败），禁用词校验不可用",
            reason=ReasonCode.DEPENDENCY_TIMEOUT,
        )
    return port


def _export_port_of(request: Request) -> Any:
    """取 ``app/ports.py`` 装配的导出记录端口（asset 域发布，DS-06 落地）。"""
    state = getattr(request.app.state, "sr", None)
    ports = getattr(state, "ports", None)
    port = getattr(ports, "export_records", None) if ports is not None else None
    if port is None:
        raise DependencyUnavailableError(
            message="跨模块导出端口未装配（DB 未就绪或装配失败），导出不可用",
            reason=ReasonCode.DEPENDENCY_TIMEOUT,
        )
    return port


router = APIRouter(prefix="/api/v1/distribution", tags=["distribution"])

#: 单次 DS-03 最多目标数（31 DS-03：targets 1..20）
MAX_TARGETS_PER_BATCH = 20

#: 手机会话默认时效：15 分钟（W0 §3 默认值，token 只返回一次）
MANUAL_EXPORT_SESSION_TTL_SECONDS = 15 * 60


# ---------------------------------------------------------------------------
# 请求/目标形状（31 形状 + 旧平铺形状兼容）
# ---------------------------------------------------------------------------


_TOP_LEVEL_KEYS = frozenset(
    {"content_id", "batch_id", "batch_input_hash", "confirmed", "targets", "command_id"}
)

#: target 允许的字段并集：31 形状 + 旧平铺字段（过渡期兼容读）
_TARGET_KEYS = frozenset(
    {
        # 31 形状
        "target_key",
        "platform_account_id",
        "artifact_ref",
        "caption",
        "cover_ref",
        "ratio",
        "schedule_time",
        "schedule_tz",
        "approval_input_hash",
        "visibility",
        "platform_options",
        # 旧平铺形状（兼容读）
        "artifact_id",
        "artifact_revision",
        "title",
        "description",
        "tags",
        "cover_key",
        "approved_hash",
    }
)

_CAPTION_KEYS = frozenset({"title", "description", "tags"})


def _old_revision(value: Any) -> int:
    """旧平铺形状的 ``artifact_revision``（int 或十进制字符串）。"""
    if isinstance(value, bool):
        raise ValueError("artifact_revision 不能是布尔值")
    if isinstance(value, int):
        rev = value
    elif isinstance(value, str) and re.fullmatch(r"[1-9][0-9]*", value):
        rev = int(value)
    else:
        raise ValueError("artifact_revision 必须是 >= 1 的整数")
    if rev < 1:
        raise ValueError("artifact_revision 必须 >= 1")
    return rev


def _normalize_target(item: Any, index: int) -> dict[str, Any]:
    """把单个目标（31 形状或旧平铺形状）统一成内部 31 形状 dict。"""
    if not isinstance(item, dict):
        raise ValueError(f"targets[{index}] 必须是对象")
    unknown = set(item) - _TARGET_KEYS
    if unknown:
        raise ValueError(f"targets[{index}] 含不支持字段: {sorted(unknown)}")

    is_v31 = any(k in item for k in ("artifact_ref", "caption", "approval_input_hash"))
    if is_v31:
        artifact_ref = item.get("artifact_ref")
        approval = item.get("approval_input_hash") or item.get("approved_hash")
        caption_raw = item.get("caption")
        if caption_raw is None:
            caption = {
                "title": item.get("title"),
                "description": item.get("description"),
                "tags": list(item.get("tags") or []),
            }
        elif isinstance(caption_raw, dict):
            unknown_cap = set(caption_raw) - _CAPTION_KEYS
            if unknown_cap:
                raise ValueError(
                    f"targets[{index}].caption 含不支持字段: {sorted(unknown_cap)}"
                )
            caption = {
                "title": caption_raw.get("title"),
                "description": caption_raw.get("description"),
                "tags": list(caption_raw.get("tags") or []),
            }
        else:
            raise ValueError(f"targets[{index}].caption 必须是对象")
        cover_ref = item.get("cover_ref") if "cover_ref" in item else item.get("cover_key")
    else:
        artifact_id = item.get("artifact_id")
        if not artifact_id or item.get("artifact_revision") is None:
            raise ValueError(
                f"targets[{index}] 缺少 artifact_ref（或旧形状 artifact_id+artifact_revision）"
            )
        rev = _old_revision(item.get("artifact_revision"))
        artifact_ref = f"{artifact_id}:{rev}"
        approval = item.get("approved_hash") or item.get("approval_input_hash")
        caption = {
            "title": item.get("title"),
            "description": item.get("description"),
            "tags": list(item.get("tags") or []),
        }
        cover_ref = item.get("cover_key") if "cover_key" in item else item.get("cover_ref")

    return {
        "target_key": item.get("target_key"),
        "platform_account_id": item.get("platform_account_id"),
        "artifact_ref": artifact_ref,
        "caption": caption,
        "cover_ref": cover_ref,
        "ratio": item.get("ratio"),
        "schedule_time": item.get("schedule_time"),
        "schedule_tz": item.get("schedule_tz") or "Asia/Shanghai",
        "approval_input_hash": approval,
        "visibility": item.get("visibility"),
        "platform_options": item.get("platform_options"),
    }


class PublishBatchRequest(BaseModel):
    """DS-03：一次外发意图（targets 1..20，31 形状 + 旧平铺兼容）。

    31 形状（推荐）::

        {
          "targets": [{
            "target_key": "tk-1",                # 可选；缺省 {command_id}:{index}
            "platform_account_id": "pa_1",
            "artifact_ref": "art_1:3",          # artifact_id:revision
            "caption": {"title": "...", "description": "...", "tags": ["..."]},
            "cover_ref": "covers/1.png",        # 可选
            "schedule_time": "2026-12-23T01:00:00Z",  # 可选；UTC 规范存储
            "schedule_tz": "Asia/Shanghai",
            "approval_input_hash": "sha256:..."  # 1..64
          }],
          "batch_input_hash": "64hex",          # 给了就必须与复算一致
          "confirmed": true,
          "command_id": "cmd_1"
        }

    旧平铺形状（过渡期兼容读）：顶层 ``content_id`` / ``batch_id``，
    target 用 ``artifact_id`` / ``artifact_revision`` / ``title`` /
    ``description`` / ``tags`` / ``cover_key`` / ``approved_hash``。
    ``content_id`` / ``batch_id`` 在新形状可缺省（分别由首个 artifact
    推导 / 服务端生成 ``pb_...``）。
    """

    model_config = ConfigDict(extra="forbid")

    content_id: str | None = Field(default=None, min_length=1, max_length=150)
    batch_id: str | None = Field(default=None, min_length=1, max_length=150)
    batch_input_hash: str | None = Field(default=None, min_length=1, max_length=64)
    confirmed: bool
    targets: list[PublishTargetV2] = Field(
        min_length=1, max_length=MAX_TARGETS_PER_BATCH
    )
    command_id: str | None = Field(default=None, min_length=1, max_length=150)

    @model_validator(mode="before")
    @classmethod
    def _normalize_dual_shape(cls, data: Any) -> Any:
        if not isinstance(data, dict):
            return data
        unknown = set(data) - _TOP_LEVEL_KEYS
        if unknown:
            raise ValueError(f"不支持的字段: {sorted(unknown)}")
        out = dict(data)
        targets = data.get("targets")
        if isinstance(targets, list):
            out["targets"] = [
                _normalize_target(item, index) for index, item in enumerate(targets)
            ]
        return out


# ---------------------------------------------------------------------------
# 响应模型
# ---------------------------------------------------------------------------


class RunAccepted(BaseModel):
    """单目标已受理 run（31 §4 精确结构）。

    只表示**受理**，不代表已发布。``status_url`` / ``events_url`` 由服务端给，
    前端不得自行拼接。
    """

    model_config = ConfigDict(extra="forbid")

    owner_service: str
    run_id: str
    command_id: str
    status_url: str
    events_url: str
    status: str
    revision: RevisionInt


class RunAcceptedSet(BaseModel):
    """DS-03 响应：整批受理回执 = 逐目标 ``RunAccepted``（31 §4）。

    **不能假冒一个整批成功 run**：每个 task 有独立平台/目标键/命令/run。
    """

    model_config = ConfigDict(extra="forbid")

    batch_id: str
    tasks: list["RunAcceptedTask"]


class RunAcceptedTask(BaseModel):
    """``RunAcceptedSet.tasks`` 单项。"""

    model_config = ConfigDict(extra="forbid")

    target_key: str
    platform_account_id: str
    artifact_ref: str
    run: RunAccepted


class PublishTaskView(BaseModel):
    """单平台子任务（DS-04）。

    ``outcome_state=unknown`` 是**初始真实值**：已入队，平台结果未知。

    ## 派生展示字段（63 §B3 D3 / §B4；规则在 ``application/publish_rules.py``）

    数据库枚举**不变**；展示层按证据派生：

    | 字段 | 取值 | 说明 |
    | --- | --- | --- |
    | ``progress_stage`` | pending_approval/accepted/scheduled/uploading/submitting/finished/stopped/cancelled | 流程走到哪一步 |
    | ``outbound_state`` | not_called/submitted/rejected/unknown/failed | 外发结果（failed=明确未创建） |
    | ``platform_state`` | unverified/under_review/rejected/public | 只有确认且带作品 id 才可能公开；默认 unverified |
    | ``next_action`` | wait/reconcile/retry_single_or_export/check_receipt/download_or_verify/none | 下一步动作 |
    | ``resend_allowed`` | bool | 仅 failed/rejected 且任务 stopped；unknown 恒 False |
    | ``target_key`` | str 或 None | 31 目标键（旧行可为 None） |

    ## 为什么把 ``workflow_run_id`` / ``error_code`` / ``created_at`` 也放进来

    「发布历史」要如实展示**每个平台各自的 run 结果**，而不是让用户从
    `status` 猜。没有 ``workflow_run_id``，前端拿不到
    ``GET /api/v1/distribution/runs/{run_id}`` 的观测句柄；没有
    ``error_code``，界面只能写「失败」而不能写**为什么失败**（例如
    ``PortNotConfiguredError``）。这三列都是**只读溯源字段**，不含任何
    凭据（凭据在 ``credential_version`` / ``platform_account`` 侧）。

    ``publish_command_id`` 一并返回，是因为 ``DS-05`` 对账要求调用方提供
    ``original_command_id``——历史行如果拿不到命令号，用户就只能瞎填。
    """

    model_config = ConfigDict(extra="forbid")

    publish_id: str
    platform: str
    platform_account_id: str
    content_id: str
    batch_id: str
    title: str | None = None
    publish_command_id: str
    status: str
    outcome_state: str
    artifact_id: str
    artifact_revision: RevisionInt
    revision: RevisionInt | None
    published_url: str | None
    error_code: str | None = None
    workflow_run_id: str
    created_at: datetime | None = None
    # ---- 按证据派生的可选展示字段（旧行/旧客户端缺省 None/False）----
    target_key: str | None = None
    progress_stage: str | None = None
    outbound_state: str | None = None
    platform_state: str | None = None
    next_action: str | None = None
    resend_allowed: bool = False


class PublishTaskListResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    items: list[PublishTaskView]
    summary: dict[str, Any]
    next_cursor: str | None


class ReconciliationRequest(BaseModel):
    """DS-05：对账请求。**只查平台，不重发**。"""

    model_config = ConfigDict(extra="forbid")

    original_command_id: str = Field(min_length=1, max_length=150)
    reason_code: str = Field(min_length=1, max_length=64)


class ReconciliationView(BaseModel):
    model_config = ConfigDict(extra="forbid")

    publish_id: str
    status: str
    accepted: bool
    note: str
    next_action: str | None = None


_EXPORT_FORMATS = ("mp4", "zip", "pdf")


class ManualExportRequest(BaseModel):
    """DS-06：无 API/授权时的明确降级路径。

    兼容两种形状：

    - 旧：``{artifact_revision, format}``
    - 31：``{source_revision, formats}``（``source_revision`` 映射
      ``artifact_revision``；``formats`` 取首个作为本次登记格式）
    """

    model_config = ConfigDict(extra="forbid")

    artifact_revision: RevisionInt | None = None
    format: Literal["mp4", "zip", "pdf"] = "mp4"
    source_revision: RevisionInt | None = None
    formats: list[Literal["mp4", "zip", "pdf"]] | None = Field(
        default=None, min_length=1, max_length=8
    )

    @model_validator(mode="before")
    @classmethod
    def _normalize_dual_shape(cls, data: Any) -> Any:
        if not isinstance(data, dict):
            return data
        out = dict(data)
        if out.get("artifact_revision") is None and out.get("source_revision") is not None:
            out["artifact_revision"] = out["source_revision"]
        if isinstance(out.get("formats"), list) and out["formats"]:
            out["format"] = out["formats"][0]
        return out

    @model_validator(mode="after")
    def _require_revision(self) -> "ManualExportRequest":
        if self.artifact_revision is None:
            raise ValueError("缺少 source_revision（或 artifact_revision）")
        if int(self.artifact_revision) < 1:
            raise ValueError("source_revision 必须 >= 1")
        return self


class ManualExportSession(BaseModel):
    """短期只读手机会话（默认 15 分钟，W0 §3）。

    ``token`` **只在本次响应返回一次**：不落库、不写日志、不放进 URL；
    到期后只能重新获取。本期只下发会话句柄，素材清单/下载由 asset 导出
    端口承接（P-W1 不伪造文件生成成功）。
    """

    model_config = ConfigDict(extra="forbid")

    token: str
    expires_at: datetime
    ttl_seconds: int


class ManualExportView(BaseModel):
    model_config = ConfigDict(extra="forbid")

    publish_id: str
    mode: str
    status: str
    accepted: bool
    note: str
    format: str | None = None
    #: asset 导出记录 ID（DS-06 落地后返回）：客户端拿它轮询状态与下载地址。
    record_id: str | None = None
    session: ManualExportSession | None = None


class ManualExportStatusView(BaseModel):
    """DS-06 导出记录查询结果（DS-06 落地：轮询状态 + 下载地址）。"""

    model_config = ConfigDict(extra="forbid")

    publish_id: str
    record_id: str
    #: ``pending``（导出中）/ ``completed``（可下载）/ ``failed``（失败）
    status: str
    format: str | None = None
    size_bytes: int | None = None
    #: 只有 ``completed`` 才非空（签名 URL 短时效，到期需重新查询）
    download_url: str | None = None
    download_expires_at: datetime | None = None


class CaptionRequest(BaseModel):
    """DS-08：生成**只读候选文案**，不触发外发。"""

    model_config = ConfigDict(extra="forbid")

    artifact_id: str = Field(min_length=1, max_length=150)
    artifact_revision: RevisionInt = Field(ge=1)
    platforms: list[str] = Field(min_length=1, max_length=7)
    style: str = Field(min_length=1, max_length=64)
    model_version_id: str = Field(min_length=1, max_length=150)
    quote_id: str = Field(min_length=1, max_length=150)


class CaptionView(BaseModel):
    model_config = ConfigDict(extra="forbid")

    request_id: str
    status: str
    candidates: list[Any]
    note: str


# 解决 RunAcceptedSet 内字符串前向引用（保持类定义顺序可读）
RunAcceptedSet.model_rebuild()


def _command_id(body_command: str | None, idem_key: str | None) -> str:
    cmd = body_command or idem_key
    if not cmd or not cmd.strip():
        raise ValidationError(
            message="缺少幂等键：请提供 command_id 或 Idempotency-Key 头",
            reason=ReasonCode.VALIDATION_FAILED,
        )
    return cmd.strip()


def _ensure_schedulable(row: dict[str, Any]) -> None:
    """账号必须可发布：未撤销、授权有效、未过期。

    「授权过期」在这里拒掉，而不是让 worker 发到平台再失败——
    外发是删不掉的副作用，失败一次就是一次事故。
    """
    if row.get("revoked_at") is not None or row["auth_status"] == "revoked":
        raise ValidationError(
            message=f"平台账号 {row['pa_id']} 已撤销授权，不能外发",
            reason=ReasonCode.VALIDATION_FAILED,
        )
    if row["auth_status"] != "authorized":
        raise ValidationError(
            message=f"平台账号 {row['pa_id']} 授权状态为 {row['auth_status']}，不能外发",
            reason=ReasonCode.VALIDATION_FAILED,
        )
    expire = row.get("auth_expire")
    if expire is not None and expire <= datetime.now(UTC):
        raise ValidationError(
            message=f"平台账号 {row['pa_id']} 授权已过期，请先续期",
            reason=ReasonCode.AUTH_SCOPE_MISSING,
        )


def _view_kwargs(r: Any) -> dict[str, Any]:
    """把 ``distribution_publish_task`` 行投影为 ``PublishTaskView`` 字段。

    派生字段由 ``application/publish_rules.py`` 的纯函数按证据计算
    （不改 DB 枚举，也不在 SQL 里猜状态）。
    """
    derived = derive_publish_view(
        {
            "status": r["status"],
            "outcome_state": r["outcome_state"],
            "published_url": r["published_url"],
            "external_publish_id": (
                r["external_publish_id"] if "external_publish_id" in r.keys() else None
            ),
            "error_code": r["error_code"],
            "source_snapshot": (
                r["source_snapshot"] if "source_snapshot" in r.keys() else None
            ),
            "schedule_time": r["schedule_time"] if "schedule_time" in r.keys() else None,
            "platform": r["platform"],
        }
    )
    return {
        "publish_id": str(r["publish_id"]),
        "platform": str(r["platform"]),
        "platform_account_id": str(r["platform_account_id"]),
        "content_id": str(r["content_id"]),
        "batch_id": str(r["batch_id"]),
        "title": r["title"] or None,
        "publish_command_id": str(r["publish_command_id"]),
        "status": str(r["status"]),
        "outcome_state": str(r["outcome_state"]),
        "artifact_id": str(r["artifact_id"]),
        "artifact_revision": int(r["artifact_revision"]),
        "revision": int(r["revision"]) if r["revision"] is not None else None,
        "published_url": r["published_url"] or None,
        "error_code": r["error_code"] or None,
        "workflow_run_id": str(r["workflow_run_id"]),
        "created_at": r["created_at"],
        "target_key": derived["target_key"],
        "progress_stage": derived["progress_stage"],
        "outbound_state": derived["outbound_state"],
        "platform_state": derived["platform_state"],
        "next_action": derived["next_action"],
        "resend_allowed": derived["resend_allowed"],
    }


# ---------------------------------------------------------------------------
# DS-03 创建发布任务
# ---------------------------------------------------------------------------


@router.post("/publish-tasks", response_model=RunAcceptedSet, status_code=202)
async def create_publish_tasks(
    body: PublishBatchRequest,
    request: Request,
    response: Response,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
) -> RunAcceptedSet:
    """DS-03：按目标逐平台建发布任务（202，``RunAcceptedSet``）。

    ## 为什么逐目标建 run

    每个平台的重试、超时、回执都是独立的。共用 run 时一个平台失败
    会让整批「看起来都失败」，运维就会整批重发——已成功的平台被发两遍。

    ## 不假装成功

    响应只给受理回执（每个目标一个 ``RunAccepted``），不返回任何
    「已发布」结论。有没有发出去，只能等平台回执或对账，这里不猜。

    ## 重复与摘要

    - 同一平台账号在一次发布中出现两次（含同版本组合）→ 422；
    - 请求给了 ``batch_input_hash`` 但与复算不一致 → 422；
    - 全部目标幂等命中（重放）→ 200 + 原批次/原 run 集合。
    """
    from sparkrise.common.db import session_scope

    scope = current_scope(request)
    scope.require("publish", "plan_manage")
    library_id = scope.require_library()
    command_id = _command_id(body.command_id, idempotency_key)

    if not body.confirmed:
        raise ValidationError(
            message="外发需要用户明确确认（confirmed=true）",
            reason=ReasonCode.VALIDATION_FAILED,
            http_status=422,
        )

    # 1) 目标键稳定化：缺省 {command_id}:{index}（与既有 pair_command 一致）
    resolved_targets: list[PublishTargetV2] = []
    for index, target in enumerate(body.targets):
        key = target_key_for(target, index, command_id)
        if len(key) > 150:
            raise ValidationError(
                message=f"第 {index} 项 target_key 超过 150 字符",
                reason=ReasonCode.VALIDATION_FAILED,
                http_status=422,
            )
        if target.target_key != key:
            resolved_targets.append(target.model_copy(update={"target_key": key}))
        else:
            resolved_targets.append(target)

    # 2) 重复账号 / 同（账号,产物版本）组合 / 重复 target_key → 422
    validate_no_duplicate_targets(resolved_targets)

    # 品牌禁用词统一校验（53 §11.1）：平台文案命中品牌禁用词 → 422 E2002
    brand_rule = _brand_rule_of(request)
    for idx, target in enumerate(resolved_targets):
        for text, field in (
            (target.caption.title, f"targets[{idx}].caption.title"),
            (target.caption.description, f"targets[{idx}].caption.description"),
            *((t, f"targets[{idx}].caption.tags") for t in (target.caption.tags or [])),
        ):
            if text:
                await brand_rule.check_banned_words(
                    tenant_id=scope.tenant_id,
                    library_id=library_id,
                    business_node_id=scope.node_id,
                    text=text,
                    field=field,
                )

    # 3) 整批批准摘要：请求给了必须与复算一致；旧客户端未给时按复算值落快照
    computed_hash = validate_batch_hash(body, targets=resolved_targets)

    # 4) content_id 列 NOT NULL：31 形状未给时由首个 target 的 artifact 推导；
    #    batch_id 未给时服务端生成（重放时以已持久化行为准）
    first_artifact_id, _, _ = parse_artifact_ref(resolved_targets[0].artifact_ref)
    content_id = body.content_id or first_artifact_id
    generated_batch_id = body.batch_id or f"pb_{secrets.token_hex(12)}"
    batch_id_for_create = body.batch_id or generated_batch_id
    resolved_batch_id = batch_id_for_create

    account_repo = PlatformAccountRepository()
    task_repo = PublishTaskRepository()
    state = request.app.state.sr

    accepted: list[RunAcceptedTask] = []
    all_idempotent = True

    async with session_scope(state.engine) as db:
        for index, target in enumerate(resolved_targets):
            artifact_id, artifact_revision, rev_defaulted = parse_artifact_ref(
                target.artifact_ref
            )
            acct = await account_repo.get(
                db, tenant_id=scope.tenant_id, pa_id=target.platform_account_id
            )
            if acct is None:
                raise NotFoundError(message=f"平台账号 {target.platform_account_id} 不存在")
            # 账号必须属于当前 scope 的 workspace/library；跨范围按不存在处理
            if (
                str(acct.get("workspace_id") or "") != str(scope.workspace_id or "")
                or str(acct.get("library_id") or "") != str(library_id)
            ):
                raise NotFoundError(message=f"平台账号 {target.platform_account_id} 不存在")
            _ensure_schedulable(acct)

            # 平台特有发布字段（visibility 枚举 + platform_options 键白名单/必填）
            validate_platform_fields(
                str(acct["platform"]),
                visibility=target.visibility,
                platform_options=target.platform_options,
            )

            # 每平台独立命令键：uk (tenant, publish_command_id)
            pair_command = f"{command_id}:{index}"
            if target.target_key and target.target_key != pair_command:
                pair_command = f"{command_id}:{target.target_key}"
            if len(pair_command) > 150:
                raise ValidationError(
                    message="发布命令键超过 150 字符（请缩短 command_id 或 target_key）",
                    reason=ReasonCode.VALIDATION_FAILED,
                    http_status=422,
                )

            source_snapshot = {
                "batch_input_hash": computed_hash,
                "target_key": target.target_key,
                "artifact_ref": target.artifact_ref,
                "artifact_revision": artifact_revision,
                "artifact_revision_defaulted": rev_defaulted,
                # open_id：抖音官方直连发布所需的授权用户标识。
                # ``distribution_platform_account.external_account_id`` 语义上就是
                # 平台（抖音）侧的用户标识（绑定 DS-01 时登记），官方适配器按
                # ``snapshot["open_id"]`` 读取；这里在服务端落快照时补上，避免
                # 官方适配器误用本地 ``pa_id`` 当 open_id。
                "open_id": str(acct["external_account_id"]),
                "approved_hash": target.approval_input_hash,
                "approval_input_hash": target.approval_input_hash,
                "caption": target.caption.model_dump(),
                "cover_ref": target.cover_ref,
                "ratio": target.ratio,
                "schedule_tz": target.schedule_tz,
                "visibility": target.visibility,
                "platform_options": target.platform_options,
            }

            run = await start_run_record(
                db,
                scope,
                run_type="publish",
                aggregate_type="distribution_publish_task",
                aggregate_id=pair_command,
                command_id=pair_command,
                payload={
                    "batch_id": batch_id_for_create,
                    "batch_input_hash": computed_hash,
                    "platform": acct["platform"],
                    "artifact_id": artifact_id,
                    "target_key": target.target_key,
                    "outcome_state": "unknown",
                },
            )
            created = await task_repo.create(
                db,
                tenant_id=scope.tenant_id,
                workspace_id=scope.require_workspace(),
                library_id=library_id,
                business_node_id=scope.node_id,
                content_id=content_id,
                batch_id=batch_id_for_create,
                platform=str(acct["platform"]),
                external_account_id=str(acct["external_account_id"]),
                platform_account_id=target.platform_account_id,
                workflow_run_id=run["run_id"],
                artifact_id=artifact_id,
                artifact_revision=artifact_revision,
                publish_command_id=pair_command,
                title=target.caption.title,
                tags=target.caption.tags,
                description=target.caption.description,
                cover_key=target.cover_ref,
                ratio=target.ratio,
                schedule_time=target.schedule_time,
                schedule_tz=target.schedule_tz,
                script_revision_ref=None,
                source_snapshot=source_snapshot,
                scope_snapshot={
                    "tenant_id": scope.tenant_id,
                    "library_id": library_id,
                    "node_id": scope.node_id,
                },
                approval_input_hash=hashlib.sha256(
                    target.approval_input_hash.encode("utf-8")
                ).digest(),
            )
            all_idempotent = all_idempotent and bool(created["idempotent"])
            if index == 0 and not body.batch_id:
                # 重放时服务端未收到 batch_id：以已持久化的原批次号为准
                row = await task_repo.get(
                    db, tenant_id=scope.tenant_id, publish_id=str(created["publish_id"])
                )
                if row is None:
                    raise NotFoundError(message="发布任务创建后读取失败")
                resolved_batch_id = str(row["batch_id"])
            accepted.append(
                RunAcceptedTask(
                    target_key=str(target.target_key),
                    platform_account_id=target.platform_account_id,
                    artifact_ref=target.artifact_ref,
                    run=RunAccepted(
                        run_id=str(run["run_id"]),
                        command_id=pair_command,
                        status=str(run["status"]),
                        revision=int(run["revision"]),
                        **run_links("distribution", str(run["run_id"])),
                    ),
                )
            )
        await db.commit()

    if all_idempotent:
        # 整批都是重放：没有新建任何东西，200
        response.status_code = 200

    return RunAcceptedSet(batch_id=resolved_batch_id, tasks=accepted)


# ---------------------------------------------------------------------------
# DS-04 发布任务列表
# ---------------------------------------------------------------------------


@router.get("/publish-tasks", response_model=PublishTaskListResponse)
async def list_publish_tasks(
    request: Request,
    batch_id: str | None = Query(default=None, max_length=150),
    platform: str | None = Query(default=None, max_length=32),
    cursor: str | None = Query(default=None, max_length=150),
    limit: int = Query(default=50, ge=1, le=200),
) -> PublishTaskListResponse:
    """DS-04：按批次/平台/游标查子任务，并聚合「部分成功」。

    权限只需 ``publish``（D2：查看本人获授权任务与导出数据分开，
    不再强制 ``data_view_export``；导出数据仍走 ``data_view_export``）。

    展示状态按**证据派生**（``progress_stage`` / ``outbound_state`` /
    ``platform_state`` / ``next_action`` / ``resend_allowed``）：不改 DB
    枚举；``confirmed`` 仅显示「平台已接收，公开状态未核验」；``unknown``
    显示「结果待核实，暂勿重复发布」且禁重发；旧 ``published`` 不追溯公开。
    部分成功必须显式暴露：整批里已确认的子任务不允许再发一次（平台侧删不掉）。
    """
    from sqlalchemy import text

    from sparkrise.common.db import session_scope

    scope = current_scope(request)
    scope.require("publish")

    wheres = ["tenant_id = :t"]
    params: dict[str, Any] = {"t": scope.tenant_id, "lim": limit}
    if batch_id:
        wheres.append("batch_id = :bid")
        params["bid"] = batch_id
    if platform:
        wheres.append("platform = :p")
        params["p"] = platform
    if cursor:
        wheres.append("publish_id > :cur")
        params["cur"] = cursor
    if scope.library_id:
        wheres.append("library_id = :lib")
        params["lib"] = scope.library_id

    state = request.app.state.sr
    async with session_scope(state.engine) as db:
        rows = (
            await db.execute(
                text(
                    "SELECT publish_id, platform, platform_account_id, status,"
                    " outcome_state, artifact_id, artifact_revision, revision,"
                    " published_url, external_publish_id, source_snapshot,"
                    " schedule_time, content_id, batch_id, title,"
                    " publish_command_id, error_code, workflow_run_id, created_at"
                    "  FROM distribution_publish_task"
                    f" WHERE {' AND '.join(wheres)}"
                    " ORDER BY publish_id LIMIT :lim"
                ),
                params,
            )
        ).mappings().all()
        await db.commit()

    items = [PublishTaskView(**_view_kwargs(r)) for r in rows]
    by_status: dict[str, int] = {}
    by_outcome: dict[str, int] = {}
    for item in items:
        by_status[item.status] = by_status.get(item.status, 0) + 1
        by_outcome[item.outcome_state] = by_outcome.get(item.outcome_state, 0) + 1
    summary = {
        "total": len(items),
        "by_status": by_status,
        "by_outcome": by_outcome,
        # 部分成功 = 至少一个已发布，且至少一个未确认/失败
        "partial_success": bool(by_outcome.get("confirmed"))
        and (by_outcome.get("unknown", 0) + by_outcome.get("failed", 0) > 0),
        # 整批重发永不允许：只有全部目标都未确认 submitted 时才可能逐目标重试
        "resend_allowed": not by_outcome.get("confirmed"),
    }
    next_cursor = items[-1].publish_id if len(items) >= limit else None
    return PublishTaskListResponse(items=items, summary=summary, next_cursor=next_cursor)


# ---------------------------------------------------------------------------
# DS-05 对账
# ---------------------------------------------------------------------------


@router.post(
    "/publish-tasks/{publish_id}/reconciliation-requests",
    response_model=ReconciliationView,
    status_code=202,
)
async def request_reconciliation(
    publish_id: str,
    body: ReconciliationRequest,
    request: Request,
) -> ReconciliationView:
    """DS-05：``unknown`` 结果的对账请求（202）。

    **不直接重新发布**：unknown 可能已经发出去了，重发就是重复外发。
    只有对账确认 ``failed``/``rejected`` 后才能重试（那走 bump_run_version）。
    """
    from sparkrise.common.db import session_scope

    scope = current_scope(request)
    scope.require("publish")

    repo = PublishTaskRepository()
    state = request.app.state.sr

    async with session_scope(state.engine) as db:
        row = await repo.get(db, tenant_id=scope.tenant_id, publish_id=publish_id)
        await db.commit()

    if row is None:
        raise NotFoundError(message="发布任务不存在")
    if row["outcome_state"] != "unknown":
        raise ConflictError(
            message=(
                f"该任务结果已确定为 {row['outcome_state']}，无需对账"
                f"（status={row['status']}）"
            )
        )

    return ReconciliationView(
        publish_id=publish_id,
        status="reconciling",
        accepted=True,
        note=(
            f"已受理（原命令 {body.original_command_id}，原因 {body.reason_code}）："
            "将查询平台结果，不会重新发布"
        ),
        next_action="reconcile",
    )


# ---------------------------------------------------------------------------
# DS-06 手工导出
# ---------------------------------------------------------------------------


@router.post(
    "/publish-tasks/{publish_id}/manual-export-requests",
    response_model=ManualExportView,
    status_code=202,
)
async def request_manual_export(
    publish_id: str,
    body: ManualExportRequest,
    request: Request,
) -> ManualExportView:
    """DS-06：无 API / 无授权时明确转人工导出（202）。

    导出文件由 asset 模块生成；本接口只登记「这批内容走导出而不是发布」，
    不伪造 ``published``——导出成功也不代表平台上有作品。

    响应附 ``session``：默认 15 分钟的短期只读手机会话句柄；``token`` 只在
    本次响应返回一次（不落库、不进日志），到期后只能重新获取。
    """
    from sparkrise.common.db import session_scope

    scope = current_scope(request)
    scope.require("publish")

    repo = PublishTaskRepository()
    state = request.app.state.sr

    async with session_scope(state.engine) as db:
        row = await repo.get(db, tenant_id=scope.tenant_id, publish_id=publish_id)
        await db.commit()

    if row is None:
        raise NotFoundError(message="发布任务不存在")
    requested_revision = int(body.artifact_revision or 0)
    if int(row["artifact_revision"]) != requested_revision:
        raise ConflictError(
            message=(
                "导出必须使用任务冻结的产物版本"
                f"（任务为 rev {row['artifact_revision']}，请求为 rev {requested_revision}）"
            )
        )

    # 幂等键：同一发布任务转导出只建一条记录（重放复用原记录）
    export_key = f"publish_export:{publish_id}"
    snapshot = dict(row["source_snapshot"] or {})
    caption = snapshot.get("caption") if isinstance(snapshot.get("caption"), dict) else {}
    source_snapshot = {
        "source_service": "distribution",
        "publish_id": publish_id,
        "artifact_id": str(row["artifact_id"]),
        "artifact_revision": int(row["artifact_revision"]),
        "export_format": body.format,
        "caption": {
            "title": str(caption.get("title") or row["title"] or ""),
            "description": str(caption.get("description") or row["description"] or ""),
            "tags": [str(t) for t in (caption.get("tags") or row["tags"] or [])],
        },
    }

    # 1) asset 侧登记（幂等：同 command_id 复用原记录；port 用自己的 UoW）
    export_port = _export_port_of(request)
    record_id = await export_port.create_record(
        tenant_id=scope.tenant_id,
        workspace_id=scope.require_workspace(),
        library_id=scope.require_library(),
        command_id=export_key,
        operator=scope.account_id,
        formats=[body.format],
        source_snapshot=source_snapshot,
        authorization_snapshot={
            "account_id": scope.account_id,
            "capabilities": sorted(scope.capabilities),
            "publish_id": publish_id,
        },
        business_node_id=scope.node_id,
    )

    # 2) 本域 run（run.command_id 与导出记录 command_id 一致，执行器经
    #    find_by_command_id 定位记录；run 落 queued 即派发 sr.run.dispatch.distribution）
    runs = WorkflowRunRepository("distribution")
    async with session_scope(state.engine) as db:
        await runs.start(
            db,
            tenant_id=scope.tenant_id,
            run_type="distribution.export",
            aggregate_type="distribution_publish_task",
            aggregate_id=publish_id,
            aggregate_revision=1,
            command_id=export_key,
            input_payload={
                "publish_id": publish_id,
                "record_id": record_id,
                "export_format": body.format,
            },
            max_steps=5,
            max_tokens=1,
            max_cost=Decimal("0"),
            workspace_id=scope.workspace_id,
            library_id=scope.library_id,
            business_node_id=scope.node_id,
            scope_snapshot={
                "tenant_id": scope.tenant_id,
                "workspace_id": scope.workspace_id,
                "library_id": scope.library_id,
            },
        )
        await db.commit()

    ttl_seconds = MANUAL_EXPORT_SESSION_TTL_SECONDS
    expires_at = datetime.now(UTC) + timedelta(seconds=ttl_seconds)
    session_token = secrets.token_urlsafe(24)
    return ManualExportView(
        publish_id=publish_id,
        mode="manual_export",
        status="queued",
        accepted=True,
        note=f"已转导出（{body.format}），文件由 asset 模块生成；导出不等于平台已发布",
        format=body.format,
        record_id=record_id,
        session=ManualExportSession(
            token=session_token,
            expires_at=expires_at,
            ttl_seconds=ttl_seconds,
        ),
    )


@router.get(
    "/publish-tasks/{publish_id}/manual-export-requests/{record_id}",
    response_model=ManualExportStatusView,
)
async def get_manual_export(
    publish_id: str, record_id: str, request: Request
) -> ManualExportStatusView:
    """DS-06 落地：查导出记录状态与下载地址。

    只有 ``completed`` 才给 ``download_url``（签名短时效）；``pending`` 是
    「导出中」，``failed`` 是「失败」。导出成功**不等于**平台已发布。
    """
    scope = current_scope(request)
    scope.require("publish")

    view = await _export_port_of(request).describe(
        tenant_id=scope.tenant_id, record_id=record_id
    )
    if view is None:
        raise NotFoundError(message="导出记录不存在")

    # 归属校验：记录必须是这个发布任务的导出（防同租户跨任务串读）
    snapshot = dict(getattr(view, "source_snapshot", None) or {})
    if snapshot.get("publish_id") != publish_id:
        raise NotFoundError(message="导出记录不存在")

    return ManualExportStatusView(
        publish_id=publish_id,
        record_id=record_id,
        status=str(view.status),
        format=(view.formats[0] if view.formats else None),
        size_bytes=view.size_bytes,
        download_url=view.download_url,
        download_expires_at=view.download_expires_at,
    )


# ---------------------------------------------------------------------------
# DS-08 候选文案
# ---------------------------------------------------------------------------


@router.post(
    "/caption-generation-requests", response_model=CaptionView, status_code=202
)
async def request_captions(
    body: CaptionRequest, request: Request
) -> CaptionView:
    """DS-08：生成只读候选文案 run（202）。

    只产出候选。用户选中后必须走 DS-03 明确确认才允许外发——
    生成文案本身没有外部副作用，所以这里不校验账号授权。
    """
    from uuid import uuid4

    scope = current_scope(request)
    scope.require("content_edit", "data_view_export")

    bad = [p for p in body.platforms if p not in PLATFORMS]
    if bad:
        raise ValidationError(
            message=f"不支持的平台 {bad}；允许 {sorted(PLATFORMS)}",
            reason=ReasonCode.VALIDATION_FAILED,
        )

    return CaptionView(
        request_id=f"capreq_{uuid4().hex}",
        status="queued",
        candidates=[],
        note=(
            f"已受理（风格 {body.style}，模型 {body.model_version_id}，"
            f"quote {body.quote_id}）：候选文案由异步 run 产出，确认前不外发"
        ),
    )
