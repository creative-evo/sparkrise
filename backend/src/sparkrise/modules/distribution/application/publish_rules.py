"""发布域**纯规则函数**（63 号 P-W1 / W0 裁决 D1~D4）。

本模块**没有任何 IO**：不查库、不发 HTTP、不读 settings。路由层（DS-03 / DS-04）、
任务层与单元测试共用同一套规则，避免「路由算一个摘要、前端算另一个摘要」或
「列表页展示一套状态、卡片展示另一套状态」。

## 规则清单

| 函数 | 作用 | 依据 |
| --- | --- | --- |
| :func:`derive_target_key` / :func:`target_key_for` | 每目标稳定键（缺省 ``{command_id}:{index}``） | 31 DS-03 targets |
| :func:`compute_batch_input_hash` | 排序后完整目标集合的确定性 SHA-256 hex | 31 DS-03：batch_input_hash 绑定排序后的完整集合 |
| :func:`validate_batch_hash` | 客户端给了摘要就必须与复算一致，否则 422 | 31 / 63 §B4 |
| :func:`validate_no_duplicate_targets` | 同账号重复、同（账号,产物版本）重复一律 422 | 31 DS-03 原文「同(account,artifact版本)重复项拒绝」 |
| :func:`derive_publish_view` | **按证据派生**的展示状态（不改 DB 枚举） | 63 §B3 D3 / §B4「外发结果按未调用、已提交、明确拒绝、结果未知区分」 |
| :func:`capability_matrix` | 账号能力矩阵（自动发布 / 手机分享 / 仅导出 + 原因） | 63 §B2 D4 / §C3 |

## 为什么 ``outbound_state`` 是 5 个值而不是 4 个

63 §B4 要求区分「未调用、已提交、明确拒绝、结果未知」四类；同时任务层
``outcome_state`` 里 ``failed`` 表示「**确定没创建**（如 401 鉴权失效）」，
``rejected`` 表示「**平台明确拒绝**（如 400 违规）」。两者对用户的恢复动作
不同（``failed`` 可修配置后重试单目标；``rejected`` 需先改内容/申诉），
所以本模块保留第五个值 ``failed`` 专门表达「明确未创建」，其余四类与 63 一一对应：

| outbound_state | 含义 | next_action |
| --- | --- | --- |
| ``not_called`` | 尚未外发（queued / 待批准 / 取消 / 手工导出） | ``wait`` / ``download_or_verify`` |
| ``submitted`` | 平台已接收（outcome_state=confirmed） | 见 platform_state（``check_receipt`` / ``none`` ...） |
| ``rejected`` | 平台明确拒绝（outcome_state=rejected） | ``retry_single_or_export`` |
| ``failed`` | 明确未创建（outcome_state=failed，如鉴权失效） | ``retry_single_or_export`` |
| ``unknown`` | 已发出但结果未知（超时/断网/缺作品 id） | ``reconcile``（**禁止重发**） |

## 为什么 ``platform_state`` 默认 ``unverified`` 而不是 ``public``

``outcome_state=confirmed`` 只代表**平台已接收并返回了作品 id**，不代表作品已经
公开可见（可能还在审核、可能仅自己可见）。没有 ``source_snapshot.audit_state``
的明确证据前，只能显示「平台已接收，公开状态未核验」。旧数据里
``status=published`` 但没有 ``external_publish_id`` / ``published_url`` 的，
同样不追溯认定为公开。
"""

from __future__ import annotations

import hashlib
import json
import re
from datetime import UTC, datetime
from typing import Any, Sequence

from pydantic import BaseModel, ConfigDict, Field, field_validator

from sparkrise.common.contracts.errors import ReasonCode, ValidationError

# ---------------------------------------------------------------------------
# 目标模型（31 形状统一内部表示）
# ---------------------------------------------------------------------------


def parse_artifact_ref(ref: str) -> tuple[str, int, bool]:
    """解析 ``artifact_ref``（``artifact_id:revision``）。

    返回 ``(artifact_id, artifact_revision, revision_defaulted)``：

    - 带 ``:rev``：``rev`` 必须是 ``>= 1`` 的十进制整数（无前导零）；
    - 不带 ``:rev``：按旧客户端兼容，``artifact_revision`` 默认 1，
      ``revision_defaulted=True`` 由调用方记进 ``source_snapshot``。
    """
    text = (ref or "").strip()
    if not text:
        raise ValueError("artifact_ref 不能为空")
    if ":" in text:
        artifact_id, rev_raw = text.rsplit(":", 1)
        artifact_id = artifact_id.strip()
        if not artifact_id:
            raise ValueError("artifact_ref 的 artifact_id 不能为空")
        if len(artifact_id) > 150:
            raise ValueError("artifact_ref 的 artifact_id 超过 150 字符")
        if not re.fullmatch(r"[1-9][0-9]*", rev_raw or ""):
            raise ValueError("artifact_ref 的版本部分必须是 >= 1 的十进制整数（artifact_id:revision）")
        revision = int(rev_raw)
        if revision < 1:
            raise ValueError("artifact_ref 的版本必须 >= 1")
        return artifact_id, revision, False
    if len(text) > 150:
        raise ValueError("artifact_ref 的 artifact_id 超过 150 字符")
    return text, 1, True


class PublishCaption(BaseModel):
    """目标文案（31：``caption{title?,description?,tags?}``）。"""

    model_config = ConfigDict(extra="forbid")

    title: str | None = Field(default=None, max_length=255)
    description: str | None = None
    tags: list[str] = Field(default_factory=list)


class PublishTargetV2(BaseModel):
    """DS-03 统一后的单目标（31 形状，旧平铺形状由路由层转换）。

    ``target_key`` 可缺省：路由层会用 ``{command_id}:{index}`` 补齐后再算摘要。
    """

    model_config = ConfigDict(extra="forbid")

    target_key: str | None = Field(default=None, min_length=1, max_length=150)
    platform_account_id: str = Field(min_length=1, max_length=150)
    artifact_ref: str = Field(min_length=1, max_length=160)
    caption: PublishCaption = Field(default_factory=PublishCaption)
    cover_ref: str | None = Field(default=None, max_length=1024)
    ratio: str | None = Field(default=None, max_length=32)
    schedule_time: datetime | None = None
    schedule_tz: str = Field(default="Asia/Shanghai", max_length=512)
    approval_input_hash: str = Field(
        min_length=1,
        max_length=64,
        description="批准时的输入指纹，用于证明外发内容与批准内容一致",
    )
    visibility: str | None = Field(
        default=None,
        max_length=32,
        description="发布可见性（各平台枚举见 PLATFORM_VISIBILITY）",
    )
    platform_options: dict[str, Any] | None = Field(
        default=None,
        description="平台特有发布字段（键白名单见 PLATFORM_OPTIONS_KEYS）",
    )

    @field_validator("artifact_ref")
    @classmethod
    def _check_artifact_ref(cls, value: str) -> str:
        # 入口就拒绝非法格式，避免坏引用流到仓储/worker 才炸
        parse_artifact_ref(value)
        return value


# ---------------------------------------------------------------------------
# 平台特有发布字段（visibility / platform_options）白名单
# ---------------------------------------------------------------------------

#: 各平台允许的可见性枚举（发布权限设置）。按用户裁决「各平台独立枚举」。
PLATFORM_VISIBILITY: dict[str, frozenset[str]] = {
    "douyin": frozenset({"public", "private", "friends"}),
    "xiaohongshu": frozenset({"public", "private"}),
    "shipinhao": frozenset({"public", "only_fans"}),
    "bilibili": frozenset({"public", "private"}),
    "kuaishou": frozenset({"public", "private"}),
    "weibo": frozenset({"public", "fans", "friends"}),
    "youtube": frozenset({"public", "unlisted", "private"}),
}

#: 各平台允许的 ``platform_options`` 键（平台特有发布字段白名单）。
#: 未列出的平台不允许任何键。
PLATFORM_OPTIONS_KEYS: dict[str, frozenset[str]] = {
    "douyin": frozenset({"poi_name"}),
    "bilibili": frozenset({"tid"}),
    "youtube": frozenset({"category_id"}),
}

#: 各平台 ``platform_options`` 的**必填**键（发布时强制客户填写）。
REQUIRED_PLATFORM_OPTIONS: dict[str, frozenset[str]] = {
    "bilibili": frozenset({"tid"}),
    "youtube": frozenset({"category_id"}),
}


def validate_platform_fields(
    platform: str,
    *,
    visibility: str | None = None,
    platform_options: dict[str, Any] | None = None,
) -> None:
    """校验平台特有发布字段（visibility 枚举 + platform_options 键白名单 + 必填）。

    - ``visibility``：给了就必须在该平台枚举内，否则 422；
    - ``platform_options``：键必须在平台白名单内（未配置键的平台拒绝任何键）；
    - 必填键（B站 ``tid``、YouTube ``category_id``）必须非空。
    """
    allowed_visibility = PLATFORM_VISIBILITY.get(platform)
    if visibility is not None:
        if allowed_visibility is None or visibility not in allowed_visibility:
            raise ValidationError(
                message=(
                    f"平台 {platform} 不支持的可见性 {visibility!r}；"
                    f"允许 {sorted(allowed_visibility or [])}"
                ),
                reason=ReasonCode.VALIDATION_FAILED,
                http_status=422,
            )

    options = {str(k): str(v) for k, v in (platform_options or {}).items()}
    allowed_keys = PLATFORM_OPTIONS_KEYS.get(platform, frozenset())
    unknown = sorted(set(options) - allowed_keys)
    if unknown:
        raise ValidationError(
            message=(
                f"平台 {platform} 不支持的发布字段 {unknown}；"
                f"允许 {sorted(allowed_keys)}"
            ),
            reason=ReasonCode.VALIDATION_FAILED,
            http_status=422,
        )

    for key in REQUIRED_PLATFORM_OPTIONS.get(platform, frozenset()):
        if not options.get(key):
            raise ValidationError(
                message=f"平台 {platform} 缺少必填发布字段 {key}",
                reason=ReasonCode.VALIDATION_FAILED,
                http_status=422,
            )


# ---------------------------------------------------------------------------
# 目标键 / 摘要 / 重复校验
# ---------------------------------------------------------------------------


def derive_target_key(command_id: str, index: int) -> str:
    """缺省目标键：``{command_id}:{index}``（与既有 ``pair_command`` 一致）。"""
    return f"{command_id}:{index}"


def target_key_for(
    target: Any, index: int, command_id: str | None = None
) -> str:
    """优先用目标自带的 ``target_key``；缺省用命令键派生。"""
    provided = _field(target, "target_key")
    if provided:
        return str(provided)
    if command_id:
        return derive_target_key(command_id, index)
    return f"target:{index}"


def _field(obj: Any, name: str, default: Any = None) -> Any:
    if isinstance(obj, dict):
        return obj.get(name, default)
    return getattr(obj, name, default)


def _utc_iso(value: Any) -> Any:
    """把排期时间规范成 UTC ISO 串（无时区按 UTC；None 保持 None）。"""
    if value is None:
        return None
    dt = value
    if isinstance(dt, str):
        try:
            dt = datetime.fromisoformat(dt.replace("Z", "+00:00"))
        except ValueError:
            return dt
    if not isinstance(dt, datetime):
        return str(dt)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC).isoformat().replace("+00:00", "Z")


def _caption_dict(raw: Any) -> dict[str, Any]:
    if isinstance(raw, dict):
        return {
            "title": raw.get("title"),
            "description": raw.get("description"),
            "tags": list(raw.get("tags") or []),
        }
    return {
        "title": _field(raw, "title"),
        "description": _field(raw, "description"),
        "tags": list(_field(raw, "tags") or []),
    }


def _platform_options_dict(raw: Any) -> dict[str, str]:
    """platform_options 在摘要里的规范表示（值统一转字符串，键排序交给 json）。"""
    if isinstance(raw, dict):
        return {str(k): str(v) for k, v in raw.items()}
    return {}


def _canonical_target(target: Any) -> dict[str, Any]:
    """单个目标在摘要里的规范表示（字段固定、键排序交给 json.dumps）。"""
    return {
        "target_key": _field(target, "target_key") or "",
        "platform_account_id": _field(target, "platform_account_id") or "",
        "artifact_ref": _field(target, "artifact_ref") or "",
        "caption": _caption_dict(_field(target, "caption")),
        "cover_ref": _field(target, "cover_ref"),
        "ratio": _field(target, "ratio"),
        "schedule_time": _utc_iso(_field(target, "schedule_time")),
        "schedule_tz": _field(target, "schedule_tz") or "Asia/Shanghai",
        "approval_input_hash": _field(target, "approval_input_hash") or "",
        "visibility": _field(target, "visibility"),
        "platform_options": _platform_options_dict(_field(target, "platform_options")),
    }


def compute_batch_input_hash(targets: Sequence[Any]) -> str:
    """对**排序后的完整目标集合**做确定性 SHA-256，返回 64 位小写 hex。

    - 排序键 ``target_key``（重复 target_key 应由
      :func:`validate_no_duplicate_targets` 提前拒绝；这里再以账号/产物做稳定
      次序，保证任何输入顺序都得到同一结果）。
    - 字段：``target_key`` / ``platform_account_id`` / ``artifact_ref`` /
      ``caption{title,description,tags}`` / ``cover_ref`` / ``ratio`` /
      ``schedule_time``（UTC 规范串） / ``schedule_tz`` / ``approval_input_hash``。
    - 序列化：``json.dumps(..., sort_keys=True, separators=(",", ":"),
      ensure_ascii=False)`` 的 UTF-8 字节。
    """
    items = [_canonical_target(t) for t in targets]
    items.sort(
        key=lambda x: (
            x["target_key"],
            x["platform_account_id"],
            x["artifact_ref"],
        )
    )
    payload = json.dumps(
        items, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def validate_batch_hash(body: Any, *, targets: Sequence[Any] | None = None) -> str:
    """校验 ``batch_input_hash``；返回复算摘要（调用方用于落 ``source_snapshot``）。

    请求**给了** ``batch_input_hash`` 就必须与复算一致，否则 422
    （错误消息含「批准摘要不一致」）。请求未给时（旧客户端过渡期）接受并
    返回复算值。``targets`` 可显式传入已补齐 ``target_key`` 的目标列表。
    """
    supplied = _field(body, "batch_input_hash")
    resolved = (
        list(targets)
        if targets is not None
        else list(_field(body, "targets") or [])
    )
    computed = compute_batch_input_hash(resolved)
    if supplied is not None and str(supplied).strip() != "":
        if str(supplied).strip().lower() != computed:
            raise ValidationError(
                message="批准摘要不一致：batch_input_hash 与目标集合复算结果不符，请重新确认后再提交",
                reason=ReasonCode.VALIDATION_FAILED,
                http_status=422,
            )
    return computed


def validate_no_duplicate_targets(targets: Sequence[Any]) -> None:
    """拒绝重复目标（422）。

    - 同 ``platform_account_id`` 重复（无论产物是否相同）→ 拒：31 原文
      「拒绝重复账号与同版本组合」，一个账号同一次发布最多出现一次；
    - 同 ``(platform_account_id, artifact_ref)`` 重复 → 拒（给出更精确消息）；
    - 同 ``target_key`` 重复 → 拒（键必须唯一，才能按 target_key 关联回执）。
    """
    seen_accounts: dict[str, int] = {}
    seen_pairs: dict[tuple[str, str], int] = {}
    seen_keys: dict[str, int] = {}
    for index, target in enumerate(targets):
        acct = str(_field(target, "platform_account_id") or "")
        ref = str(_field(target, "artifact_ref") or "")
        key = _field(target, "target_key")
        if key:
            k = str(key)
            if k in seen_keys:
                raise ValidationError(
                    message=f"target_key 重复（{k}，第 {seen_keys[k]} 与第 {index} 项）；每个目标必须唯一",
                    reason=ReasonCode.VALIDATION_FAILED,
                    http_status=422,
                )
            seen_keys[k] = index
        pair = (acct, ref)
        if pair in seen_pairs:
            raise ValidationError(
                message=(
                    f"重复的账号与产物版本组合（账号 {acct}，产物 {ref}）；"
                    "同一账号同一产物版本在一次发布中只能出现一次"
                ),
                reason=ReasonCode.VALIDATION_FAILED,
                http_status=422,
            )
        if acct in seen_accounts:
            raise ValidationError(
                message=f"重复的平台账号 {acct}；同一账号在一次发布中只能出现一次（第 {seen_accounts[acct]} 与第 {index} 项）",
                reason=ReasonCode.VALIDATION_FAILED,
                http_status=422,
            )
        seen_pairs[pair] = index
        seen_accounts[acct] = index


# ---------------------------------------------------------------------------
# 展示状态派生（D3：按证据派生，不改 DB 枚举）
# ---------------------------------------------------------------------------

#: 尚未外发的 ``status``（取消也只在尚未外发时允许）
_NOT_CALLED_STATUSES = frozenset(
    {"queued", "pending_approval", "pending_review", "cancelled"}
)

#: 视为「公开状态」的审核证据（必须来自 source_snapshot.audit_state）
_AUDIT_STATES = frozenset({"under_review", "rejected", "public"})

#: 手工/导出投递方式（source_snapshot 标记）
_MANUAL_MODES = frozenset({"manual_export", "export", "mobile_share", "manual"})


def _snapshot_of(row: Any) -> dict[str, Any]:
    raw = _field(row, "source_snapshot")
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError:
            raw = {}
    return raw if isinstance(raw, dict) else {}


def _progress_stage(
    status: str, schedule_time: Any, snapshot: dict[str, Any]
) -> str:
    if status in {"pending_approval", "pending_review"}:
        return "pending_approval"
    if status == "queued":
        return "scheduled" if schedule_time else "accepted"
    if status == "publishing":
        stage = str(snapshot.get("stage") or "").strip().lower()
        return stage if stage in {"uploading", "submitting"} else "uploading"
    if status == "published":
        return "finished"
    if status in {"failed", "dead"}:
        return "stopped"
    if status == "cancelled":
        return "cancelled"
    return status


def _outbound_state(status: str, outcome: str) -> str:
    if status in _NOT_CALLED_STATUSES:
        # DB 里 queued 的 outcome_state 初始就是 unknown，但**还没外发**，
        # 必须显示 not_called 而不是「结果未知」。
        return "not_called"
    if outcome == "confirmed":
        return "submitted"
    if outcome == "rejected":
        return "rejected"
    if outcome == "failed":
        return "failed"
    return "unknown"


def _platform_state(
    outcome: str, *, has_receipt: bool, snapshot: dict[str, Any]
) -> str:
    """只有确认且带作品 id / 链接时才可能公开；否则一律 unverified。"""
    audit = str(snapshot.get("audit_state") or "").strip().lower()
    if outcome == "confirmed" and has_receipt:
        if audit in _AUDIT_STATES:
            return audit
        return "unverified"
    # 未确认前绝不能显示 public：audit_state=public 缺少 confirmed 证据时不采信
    if audit in {"under_review", "rejected"}:
        return audit
    return "unverified"


def _is_manual_or_export(snapshot: dict[str, Any]) -> bool:
    for key in ("delivery_mode", "mode", "source"):
        if str(snapshot.get(key) or "").strip().lower() in _MANUAL_MODES:
            return True
    return bool(snapshot.get("manual_export"))


def _next_action(
    outbound: str,
    platform_state: str,
    *,
    status: str,
    platform: str,
    snapshot: dict[str, Any],
) -> str:
    if outbound == "unknown":
        return "reconcile"
    if outbound in {"rejected", "failed"}:
        return "retry_single_or_export"
    if outbound == "submitted":
        if platform_state == "unverified":
            return "check_receipt"
        if platform_state == "under_review":
            return "wait"
        if platform_state == "public":
            return "none"
        # audit_state=rejected（平台审核未通过）：只允许单目标处理，绝不整批重发
        return "retry_single_or_export"
    if outbound == "not_called":
        if status == "cancelled":
            return "none"
        if _is_manual_or_export(snapshot) or platform == "xiaohongshu":
            return "download_or_verify"
        return "wait"
    return "wait"


def derive_publish_view(task_row: Any) -> dict[str, Any]:
    """从发布任务行派生展示字段（**只读行数据，无 IO**）。

    派生字段：

    - ``progress_stage``：``pending_approval | accepted | scheduled |
      uploading | submitting | finished | stopped | cancelled``
    - ``outbound_state``：``not_called | submitted | rejected | unknown | failed``
    - ``platform_state``：``unverified | under_review | rejected | public``
    - ``next_action``：``wait | reconcile | retry_single_or_export |
      check_receipt | download_or_verify | none``
    - ``resend_allowed``：仅 ``outbound_state ∈ {failed, rejected}`` 且
      ``status ∈ {failed, dead}`` 为 True；``unknown`` **恒 False**
    - ``target_key``：取自 ``source_snapshot.target_key``（旧行可为 None）
    """
    status = str(_field(task_row, "status") or "").strip().lower()
    outcome = str(_field(task_row, "outcome_state") or "").strip().lower()
    snapshot = _snapshot_of(task_row)
    platform = str(_field(task_row, "platform") or "").strip().lower()
    has_receipt = bool(_field(task_row, "published_url")) or bool(
        _field(task_row, "external_publish_id")
    )

    progress = _progress_stage(status, _field(task_row, "schedule_time"), snapshot)
    outbound = _outbound_state(status, outcome)
    platform_state = _platform_state(outcome, has_receipt=has_receipt, snapshot=snapshot)
    next_action = _next_action(
        outbound,
        platform_state,
        status=status,
        platform=platform,
        snapshot=snapshot,
    )
    resend_allowed = outbound in {"failed", "rejected"} and status in {
        "failed",
        "dead",
    }
    target_key = snapshot.get("target_key") or _field(task_row, "target_key")
    return {
        "target_key": str(target_key) if target_key else None,
        "progress_stage": progress,
        "outbound_state": outbound,
        "platform_state": platform_state,
        "next_action": next_action,
        "resend_allowed": bool(resend_allowed),
    }


# ---------------------------------------------------------------------------
# 账号能力矩阵
# ---------------------------------------------------------------------------


def _as_datetime(value: Any) -> datetime | None:
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        dt = value
    elif isinstance(value, str):
        try:
            dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
    else:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def capability_matrix(
    account_row: Any,
    *,
    now: datetime | None = None,
    xhs_sdk_approved: bool = False,
) -> dict[str, Any]:
    """账号可用的发布方式（只读账号行，无 DB/无外部调用）。

    返回 ``{can_auto_publish, can_mobile_share, can_export, reasons}``：

    - 抖音：``auth_status=authorized``、未撤销、未过期 → ``can_auto_publish``；
    - 小红书：SDK 获批（``xhs_sdk_approved=True``）且授权有效才
      ``can_mobile_share``；**默认未获批 → False + reason**（仅导出提示）；
    - 其余平台或未授权账号：只能导出；
    - 所有平台 ``can_export=True``（导出不等于平台已发布，不记成功）。
    """
    platform = str(_field(account_row, "platform") or "").strip().lower()
    auth_status = str(_field(account_row, "auth_status") or "").strip().lower()
    revoked_at = _field(account_row, "revoked_at")
    expire = _as_datetime(_field(account_row, "auth_expire"))
    current = _as_datetime(now) or datetime.now(UTC)

    authorized = revoked_at is None and auth_status == "authorized"
    expired = expire is not None and expire <= current

    reasons: list[str] = []
    can_auto = platform == "douyin" and authorized and not expired
    can_mobile = (
        platform == "xiaohongshu" and xhs_sdk_approved and authorized and not expired
    )

    if platform == "douyin":
        if revoked_at is not None or auth_status == "revoked":
            reasons.append("平台账号已撤销授权：不能自动发布，仅可导出并在手机端手动发布")
        elif auth_status != "authorized":
            reasons.append(
                f"平台账号授权状态为 {auth_status}：不能自动发布，仅可导出并在手机端手动发布"
            )
        elif expired:
            reasons.append("平台账号授权已过期，请先续期；当前仅可导出并在手机端手动发布")
    elif platform == "xiaohongshu":
        if not xhs_sdk_approved:
            reasons.append("小红书 JS SDK 未获批：仅提供素材导出与文案复制，由用户在手机端手动发布")
        elif revoked_at is not None or auth_status == "revoked":
            reasons.append("平台账号已撤销授权：不能分享，仅可导出")
        elif auth_status != "authorized":
            reasons.append(f"平台账号授权状态为 {auth_status}：不能分享，仅可导出")
        elif expired:
            reasons.append("平台账号授权已过期，请先续期；当前仅可导出")
    else:
        reasons.append(
            f"平台 {platform or '未知'} 官方发布接口未接入：仅提供导出与文案复制，不自动外发"
        )

    return {
        "can_auto_publish": bool(can_auto),
        "can_mobile_share": bool(can_mobile),
        "can_export": True,
        "reasons": reasons,
    }


__all__ = [
    "PublishCaption",
    "PublishTargetV2",
    "capability_matrix",
    "compute_batch_input_hash",
    "derive_publish_view",
    "derive_target_key",
    "parse_artifact_ref",
    "target_key_for",
    "validate_batch_hash",
    "validate_no_duplicate_targets",
]
