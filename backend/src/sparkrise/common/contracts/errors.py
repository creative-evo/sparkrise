"""统一错误码、异常层次与安全错误信封。

依据：
- `03` §223：11 个系统码 E0001~E0011 及其 HTTP 状态
- `03` §208-223 / §442-457：16 个业务码 E1001~E7002 及其 HTTP 状态
- `31` §17：错误 data 只含安全 ``reason``/``field_errors[{path,rule}]``/``retry_after_seconds``
- `31` §249 / §304：HIER / AUTH 域的 ``data.reason`` 白名单
- `37` §13.1：错误响应必须带 trace_id 且不含敏感正文

设计要点：
1. 错误码是**枚举**，不可动态拼接
2. ``reason`` 必须是**注册表里的白名单值**，防止把内部细节透给前端
3. HTTP 状态由错误码决定，不在调用处手写
4. 信封固定四个顶层字段：``code``/``message``/``data``/``trace_id``
   （`03` §1 原文「响应统一{code,message,data,trace_id}」——**键名是
   ``code`` 不是 ``error``**；`03` §11 与 `31` §571 同值。早期实现输出
   ``error``，前端整套错误分支都按 ``error`` 解析，是一处契约级走偏）
"""

from __future__ import annotations

from enum import StrEnum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class ErrorCode(StrEnum):
    """错误码（`03` §223 系统码 11 个 + §208-223 业务码 16 个）。

    值即 wire 上的 ``code`` 字段，前端按此分支提示。
    """

    INVALID_ARGUMENT = "E0001"  # 参数/唯一性冲突 → 400/422
    UNAUTHENTICATED = "E0002"  # 未登录 → 401
    FORBIDDEN = "E0003"  # 越权 → 403
    NOT_FOUND = "E0004"  # 对象不存在或不披露跨范围对象 → 404
    CONFLICT = "E0005"  # 业务状态/活跃引用冲突 → 409
    INTERNAL = "E0006"  # 内部异常 → 500
    DEPENDENCY_UNAVAILABLE = "E0007"  # 依赖不可用 → 503
    RATE_LIMITED = "E0008"  # 限流 → 429
    REVISION_MISMATCH = "E0009"  # 修订冲突 → 409
    IDEMPOTENCY_KEY_REUSED = "E0010"  # 幂等键异 hash → 409
    POLICY_NOT_CONFIGURED = "E0011"  # 策略/定价未配置 → 503

    # ------------------------------------------------------------------
    # 业务码（`03` §208-223 表格原文，§442-457 是同一批码的用户可见释义）
    #
    # **不许自造**。这 16 个码在契约里逐条给了「HTTP 状态 + 阶段 + 语义 +
    # 恢复路径」，缺了它们，业务失败只能退化成 E0005/E0006，前端无法区分
    # 「点数不够」和「审核不通过」——两者的用户动作完全不同。
    #
    # 编号前缀即业务域：E1 素材上传/解析、E2 规划/品牌合规、E3 生成/点数/
    # 审核、E4 编辑/镜头、E5 平台授权/发布、E6 数据同步/授权、E7 来源/版权。
    # ------------------------------------------------------------------

    # ---- E1 素材（`03` §208-209）----
    UPLOAD_FAILED = "E1001"  # 502 真实上传/对象完成失败；保留 intent 供重试
    PARSE_FAILED = "E1002"  # 422 已确认解析失败；可按阶段重试/人工标注
    # ---- E2 规划（`03` §210-211）----
    PLAN_INCOMPLETE = "E2001"  # 422 必要输入不足/不满足明确约束；返回缺失项
    BRAND_RULE_VIOLATION = "E2002"  # 422 品牌禁用词/规则命中；返回脱敏定位
    # ---- E3 生成（`03` §212-214）----
    GENERATION_FAILED = "E3001"  # 500 已确认生成失败；点数状态独立返回
    POINTS_INSUFFICIENT = "E3002"  # 409 可用点数不足本次冻结报价
    REVIEW_REJECTED = "E3003"  # 422 已确认审核不通过；返回规则/证据定位
    # ---- E4 编辑（`03` §215-216）----
    EDIT_REVISION_CONFLICT = "E4001"  # 409 编辑 revision 冲突；对比/另存
    SHOT_REGENERATE_FAILED = "E4002"  # 502 镜头重生成已确认失败；旧画面保留
    # ---- E5 发布（`03` §217-219）----
    PLATFORM_UNAUTHORIZED = "E5001"  # 403 平台未授权/范围不足
    PUBLISH_REJECTED = "E5002"  # 502 平台已明确拒绝；unknown 不用此码
    PLATFORM_UNAVAILABLE = "E5003"  # 503 平台接口不可用/不支持
    # ---- E6 数据（`03` §220-221）----
    SYNC_FAILED = "E6001"  # 502 数据同步已失败；补偿有上限
    DATA_AUTH_EXPIRED = "E6002"  # 403 数据读取授权到期；不回落假指标
    # ---- E7 来源/版权（`03` §222-223）----
    SOURCE_UNRESOLVABLE = "E7001"  # 422 链接/来源不能解析；不能绕 SSRF
    COPYRIGHT_UNAVAILABLE = "E7002"  # 403 不能直接搬运/缺适用使用权


#: 错误码 → HTTP 状态（`03` §223）。E0001 默认 400；
#: 需要 422 时调用方显式传 ``http_status=422``（语义校验 vs 格式校验）。
#:
#: 业务码的状态**由契约逐条给定**，不是按语义推的：例如 E3001 生成失败是
#: 500（服务端已确认自身失败），而 E4002 镜头重生成失败是 502（上游副作用
#: 失败）。照抄契约，不自行归类。
ERROR_HTTP_STATUS: dict[ErrorCode, int] = {
    ErrorCode.INVALID_ARGUMENT: 400,
    ErrorCode.UNAUTHENTICATED: 401,
    ErrorCode.FORBIDDEN: 403,
    ErrorCode.NOT_FOUND: 404,
    ErrorCode.CONFLICT: 409,
    ErrorCode.INTERNAL: 500,
    ErrorCode.DEPENDENCY_UNAVAILABLE: 503,
    ErrorCode.RATE_LIMITED: 429,
    ErrorCode.REVISION_MISMATCH: 409,
    ErrorCode.IDEMPOTENCY_KEY_REUSED: 409,
    ErrorCode.POLICY_NOT_CONFIGURED: 503,
    # ---- 业务码（`03` §208-223）----
    ErrorCode.UPLOAD_FAILED: 502,
    ErrorCode.PARSE_FAILED: 422,
    ErrorCode.PLAN_INCOMPLETE: 422,
    ErrorCode.BRAND_RULE_VIOLATION: 422,
    ErrorCode.GENERATION_FAILED: 500,
    ErrorCode.POINTS_INSUFFICIENT: 409,
    ErrorCode.REVIEW_REJECTED: 422,
    ErrorCode.EDIT_REVISION_CONFLICT: 409,
    ErrorCode.SHOT_REGENERATE_FAILED: 502,
    ErrorCode.PLATFORM_UNAUTHORIZED: 403,
    ErrorCode.PUBLISH_REJECTED: 502,
    ErrorCode.PLATFORM_UNAVAILABLE: 503,
    ErrorCode.SYNC_FAILED: 502,
    ErrorCode.DATA_AUTH_EXPIRED: 403,
    ErrorCode.SOURCE_UNRESOLVABLE: 422,
    ErrorCode.COPYRIGHT_UNAVAILABLE: 403,
}


class ReasonCode(StrEnum):
    """``data.reason`` 白名单（`31` §249 / §304 + `37`）。

    新增 reason 必须先加进本枚举，否则拒绝构造异常——这是防止
    「随手写个 reason 把内部信息透出去」的硬闸门。
    """

    # ---- 层级 / 素材树（31 §249）----
    HIER_INVALID_EDGE = "HIER_INVALID_EDGE"
    HIER_CYCLE = "HIER_CYCLE"
    HIER_DEPTH_EXCEEDED = "HIER_DEPTH_EXCEEDED"
    HIER_PARENT_NOT_FOUND = "HIER_PARENT_NOT_FOUND"
    HIER_ACTIVE_REFERENCE = "HIER_ACTIVE_REFERENCE"

    # ---- 身份 / 权限（31 §304）----
    AUTH_REALM_MISMATCH = "AUTH_REALM_MISMATCH"
    AUTH_MFA_REQUIRED = "AUTH_MFA_REQUIRED"
    AUTH_SELF_APPROVAL_DENIED = "AUTH_SELF_APPROVAL_DENIED"
    AUTH_SCOPE_MISSING = "AUTH_SCOPE_MISSING"
    AUTH_SESSION_EXPIRED = "AUTH_SESSION_EXPIRED"
    AUTH_CSRF_INVALID = "AUTH_CSRF_INVALID"
    #: 操作参数已被修改，需重新查看后再审批（`03` §9.3 原文注册值）。
    #: 与 ``REVISION_CONFLICT`` 的区别：后者是「行被并发改了」，
    #: 前者是「这份操作的意图变了」——前端据此提示「重新填写」。
    OPERATION_CHANGED = "OPERATION_CHANGED"
    #: 审批人的 MFA 超出 5 分钟窗口，需重新 step-up（`31` §18.2 原文注册值）。
    #: **不允许降级为单人审批**，必须由原审批人重做 MFA。
    APPROVER_REAUTH_REQUIRED = "APPROVER_REAUTH_REQUIRED"

    # ---- 通用 ----
    VALIDATION_FAILED = "VALIDATION_FAILED"
    INPUT_NOT_READY = "INPUT_NOT_READY"
    UNIQUE_CONFLICT = "UNIQUE_CONFLICT"
    CURSOR_EXPIRED = "CURSOR_EXPIRED"
    IDEMPOTENCY_KEY_HASH_MISMATCH = "IDEMPOTENCY_KEY_HASH_MISMATCH"
    REVISION_CONFLICT = "REVISION_CONFLICT"
    DEPENDENCY_TIMEOUT = "DEPENDENCY_TIMEOUT"
    RATE_LIMIT_EXCEEDED = "RATE_LIMIT_EXCEEDED"
    POLICY_MISSING = "POLICY_MISSING"
    NOT_IMPLEMENTED = "NOT_IMPLEMENTED"

    # ---- 预算 / 计费（ai 模块）----
    #: 预算额度不足（limit - spent - reserved < 申请额）。
    #: **不可降级为「先跑后付」**——超支是事故，必须拒绝。
    BUDGET_EXCEEDED = "BUDGET_EXCEEDED"
    #: 同一父步骤已有活跃调用（``active_parent_slot`` 冲突）。
    #: 说明上游重试未等旧调用结束，会双倍计费。
    CALL_SLOT_OCCUPIED = "CALL_SLOT_OCCUPIED"
    #: 供应商账单条目重复入账（``provider_charge_key`` 命中）。
    CHARGE_ALREADY_RECORDED = "CHARGE_ALREADY_RECORDED"
    # ---- 市场数据（CHG-013，03 §19 登记；不透传供应商原文）----
    MARKET_DISABLED = "MARKET_DISABLED"
    MARKET_NOT_AUTHORIZED = "MARKET_NOT_AUTHORIZED"
    MARKET_CAPABILITY_UNSUPPORTED = "MARKET_CAPABILITY_UNSUPPORTED"
    MARKET_PROVIDER_PERMISSION = "MARKET_PROVIDER_PERMISSION"
    MARKET_BUDGET_EXHAUSTED = "MARKET_BUDGET_EXHAUSTED"
    MARKET_SESSION_CONFIRMATION_REQUIRED = "MARKET_SESSION_CONFIRMATION_REQUIRED"
    MARKET_QUOTE_STALE = "MARKET_QUOTE_STALE"
    MARKET_EVIDENCE_EXPIRED = "MARKET_EVIDENCE_EXPIRED"
    #: 对标报告缺少可用证据（cohort_ref 不存在/非本人/未完成/证据过期）→ 409 E0005，
    #: 不建 run、不扣费（R3：`03:229` 后 reason 表同步登记）。
    REPORT_EVIDENCE_MISSING = "REPORT_EVIDENCE_MISSING"


class FieldError(BaseModel):
    """单个字段的校验错误（`31` §17）。"""

    model_config = ConfigDict(extra="forbid", frozen=True)

    path: str = Field(description="JSON 路径，如 `body.name` 或 `items[0].id`")
    rule: str = Field(description="失败规则标识，如 `required`/`max_length`/`enum`")


class ErrorData(BaseModel):
    """错误详情。**只允许安全字段**，禁止回显被拒绝的原文/口令/token。"""

    model_config = ConfigDict(extra="forbid")

    reason: ReasonCode | None = Field(
        default=None, description="白名单内的原因码，供前端精确提示"
    )
    field_errors: list[FieldError] | None = Field(
        default=None, description="字段级错误，仅 E0001 使用"
    )
    retry_after_seconds: int | None = Field(
        default=None, ge=0, description="仅 E0007/E0008 使用，提示客户端重试间隔"
    )


class ErrorEnvelope(BaseModel):
    """统一错误响应信封（`03` §1 + `31` §17）。

    顶层四键固定为 ``code``/``message``/``data``/``trace_id``。
    ``trace_id`` 必填——`03` 要求「所有错误含 trace_id 和可执行恢复路径」。
    """

    model_config = ConfigDict(extra="forbid")

    code: ErrorCode
    message: str = Field(description="面向用户的安全提示，不得含内部细节")
    trace_id: str = Field(description="W3C traceparent 的 trace-id 部分（32 hex）")
    data: ErrorData = Field(default_factory=ErrorData)


class AppError(Exception):
    """应用异常基类。

    所有业务/接口异常都必须继承本类并经由 ``app.middleware.error_handler``
    转成 ``ErrorEnvelope``，禁止在路由里手搓 JSONResponse。
    """

    code: ErrorCode = ErrorCode.INTERNAL
    default_message: str = "服务暂时不可用"

    def __init__(
        self,
        message: str | None = None,
        *,
        reason: ReasonCode | None = None,
        field_errors: list[FieldError] | None = None,
        retry_after_seconds: int | None = None,
        http_status: int | None = None,
        trace_id: str | None = None,
    ) -> None:
        self.message = message or self.default_message
        self.data = ErrorData(
            reason=reason,
            field_errors=field_errors,
            retry_after_seconds=retry_after_seconds,
        )
        self.http_status = http_status or ERROR_HTTP_STATUS[self.code]
        self.trace_id = trace_id
        super().__init__(self.message)

    def to_envelope(self, trace_id: str) -> ErrorEnvelope:
        return ErrorEnvelope(
            code=self.code,
            message=self.message,
            trace_id=trace_id,
            data=self.data,
        )


# ---------------------------------------------------------------------------
# 具体异常（每个错误码一个，调用处语义清晰）
# ---------------------------------------------------------------------------


class ValidationError(AppError):
    """E0001 参数错误。需要 422 时传 ``http_status=422``。"""

    code = ErrorCode.INVALID_ARGUMENT
    default_message = "请求参数不合法"


class UnauthenticatedError(AppError):
    """E0002 未登录。"""

    code = ErrorCode.UNAUTHENTICATED
    default_message = "请先登录"


class ForbiddenError(AppError):
    """E0003 越权。"""

    code = ErrorCode.FORBIDDEN
    default_message = "无权执行此操作"


class NotFoundError(AppError):
    """E0004 对象不存在。**跨范围对象也返回本错，不泄露存在性**。"""

    code = ErrorCode.NOT_FOUND
    default_message = "对象不存在"


class ConflictError(AppError):
    """E0005 业务状态/活跃引用冲突。"""

    code = ErrorCode.CONFLICT
    default_message = "当前状态不允许此操作"


class InternalError(AppError):
    """E0006 内部异常。**message 固定，不回显堆栈**。"""

    code = ErrorCode.INTERNAL
    default_message = "服务内部错误"


class DependencyUnavailableError(AppError):
    """E0007 依赖不可用（供应商/平台/DB）。"""

    code = ErrorCode.DEPENDENCY_UNAVAILABLE
    default_message = "依赖服务暂时不可用"


class RateLimitedError(AppError):
    """E0008 限流。``retry_after_seconds`` 应由调用方给出。"""

    code = ErrorCode.RATE_LIMITED
    default_message = "请求过于频繁，请稍后再试"


class RevisionMismatchError(AppError):
    """E0009 修订冲突（乐观锁 revision 不匹配）。"""

    code = ErrorCode.REVISION_MISMATCH
    default_message = "数据已被他人修改，请刷新后重试"


class IdempotencyKeyReusedError(AppError):
    """E0010 同一幂等键用于不同请求体。"""

    code = ErrorCode.IDEMPOTENCY_KEY_REUSED
    default_message = "幂等键已用于其他请求"


class PolicyNotConfiguredError(AppError):
    """E0011 策略/定价未配置——**必须拒绝，不能默认放行**。"""

    code = ErrorCode.POLICY_NOT_CONFIGURED
    default_message = "该功能尚未完成配置"


# ---------------------------------------------------------------------------
# 业务异常（`03` §208-223，16 个业务码各一个）
#
# 与系统异常分开列，因为它们的 HTTP 状态不是「按语义推」的，而是契约逐条
# 指定的（E1001/E4002/E5002/E6001 都是 502，E3001 是 500）。
# 调用处直接用类名，语义比手写 ``ConflictError(code=...)`` 清楚得多。
# ---------------------------------------------------------------------------


class UploadFailedError(AppError):
    """E1001 上传未完成（502）。"""

    code = ErrorCode.UPLOAD_FAILED
    default_message = "上传未完成，请从原上传任务继续"


class ParseFailedError(AppError):
    """E1002 素材解析失败（422）。"""

    code = ErrorCode.PARSE_FAILED
    default_message = "素材解析失败，可重试或补充资料"


class PlanIncompleteError(AppError):
    """E2001 规划信息不完整（422）。"""

    code = ErrorCode.PLAN_INCOMPLETE
    default_message = "规划信息不完整，请补齐后重试"


class BrandRuleViolationError(AppError):
    """E2002 品牌禁用词/规则命中（422）。"""

    code = ErrorCode.BRAND_RULE_VIOLATION
    default_message = "内容不符合当前品牌规则"


class GenerationFailedError(AppError):
    """E3001 生成未完成（500）。"""

    code = ErrorCode.GENERATION_FAILED
    default_message = "生成未完成，请稍后核对"


class PointsInsufficientError(AppError):
    """E3002 可用点数不足（409）。

    与 :class:`InsufficientBudgetError` 不同：后者是 **AI 供应商现金费用**
    的 run 级上限，本类是**客户点数**不足冻结报价。两者混用会让前端
    把「联系管理员充值点数」错提示成「稍后重试」。
    """

    code = ErrorCode.POINTS_INSUFFICIENT
    default_message = "可用点数不足，请调整任务或联系管理员"


class PointsFeatureDisabledError(AppError):
    """E0011 点数功能未启用（503）。

    ``SPARKRISE_POINTS_ENABLED=false``（默认）时，只读的「点数交易」
    （报价/账户流水/充值/管理端查询）仍可用；任何需要冻结点数才能受理的
    写入口返回本错误，而不是静默免费放行（``03``：未配置定价不许当成 0 点）。
    """

    code = ErrorCode.POLICY_NOT_CONFIGURED
    default_message = "点数功能尚未启用"


class ReviewRejectedError(AppError):
    """E3003 内容审核未通过（422）。"""

    code = ErrorCode.REVIEW_REJECTED
    default_message = "内容审核未通过，请修改后重新提交"


class EditRevisionConflictError(AppError):
    """E4001 编辑版本冲突（409）。"""

    code = ErrorCode.EDIT_REVISION_CONFLICT
    default_message = "版本已被修改，请对比后再保存"


class ShotRegenerateFailedError(AppError):
    """E4002 镜头重生成未完成（502）。"""

    code = ErrorCode.SHOT_REGENERATE_FAILED
    default_message = "镜头重生成未完成，已保留原画面"


class PlatformUnauthorizedError(AppError):
    """E5001 平台未授权或权限不足（403）。"""

    code = ErrorCode.PLATFORM_UNAUTHORIZED
    default_message = "平台未授权，请先完成授权"


class PublishRejectedError(AppError):
    """E5002 平台已明确拒绝发布（502）。"""

    code = ErrorCode.PUBLISH_REJECTED
    default_message = "发布被平台拒绝"


class PlatformUnavailableError(AppError):
    """E5003 平台接口暂不可用或不支持（503）。"""

    code = ErrorCode.PLATFORM_UNAVAILABLE
    default_message = "当前平台接口暂不可用"


class SyncFailedError(AppError):
    """E6001 数据同步未完成（502）。"""

    code = ErrorCode.SYNC_FAILED
    default_message = "数据同步未完成"


class DataAuthorizationExpiredError(AppError):
    """E6002 数据来源授权已到期（403）。"""

    code = ErrorCode.DATA_AUTH_EXPIRED
    default_message = "数据来源授权已到期，请重新授权"


class SourceUnresolvableError(AppError):
    """E7001 无法识别此来源（422）。"""

    code = ErrorCode.SOURCE_UNRESOLVABLE
    default_message = "无法识别此来源，请改用文本或文件输入"


class CopyrightUnavailableError(AppError):
    """E7002 缺少适用版权或使用许可（403）。"""

    code = ErrorCode.COPYRIGHT_UNAVAILABLE
    default_message = "缺少可用的使用许可"


class InsufficientBudgetError(AppError):
    """预算额度不足。

    归到 ``E0005 CONFLICT`` 而非 ``E0011``：策略**已**配置，只是钱不够，
    语义是业务状态冲突，前端应提示「额度不足，请联系管理员充值/调额」，
    而不是「功能未配置」。
    """

    code = ErrorCode.CONFLICT
    default_message = "AI 调用额度不足"


#: 错误码 → 异常类，供中间件反查（也可用于测试断言）
ERROR_CLASS_BY_CODE: dict[ErrorCode, type[AppError]] = {
    cls.code: cls
    for cls in (
        ValidationError,
        UnauthenticatedError,
        ForbiddenError,
        NotFoundError,
        ConflictError,
        InternalError,
        DependencyUnavailableError,
        RateLimitedError,
        RevisionMismatchError,
        IdempotencyKeyReusedError,
        PolicyNotConfiguredError,
        # ---- 业务码（`03` §208-223）----
        UploadFailedError,
        ParseFailedError,
        PlanIncompleteError,
        BrandRuleViolationError,
        GenerationFailedError,
        PointsInsufficientError,
        ReviewRejectedError,
        EditRevisionConflictError,
        ShotRegenerateFailedError,
        PlatformUnauthorizedError,
        PublishRejectedError,
        PlatformUnavailableError,
        SyncFailedError,
        DataAuthorizationExpiredError,
        SourceUnresolvableError,
        CopyrightUnavailableError,
        # InsufficientBudgetError 与 ConflictError 同为 E0005，
        # 不注册进本表（反查按错误码走，同码只留基类即可）。
    )
}


def error_payload(env: ErrorEnvelope) -> dict[str, Any]:
    """把信封转成 JSON-safe dict，``None`` 字段剔除（避免前端收到 null 噪音）。

    键序与 `03` §1 原文一致：``code`` / ``message`` / ``data`` / ``trace_id``。
    **``code`` 是冻结契约的键名**，改动会让前端按错误码分支的整条链路失效。
    """
    data = env.data.model_dump(exclude_none=True)
    out: dict[str, Any] = {
        "code": env.code.value,
        "message": env.message,
    }
    if data:
        out["data"] = data
    out["trace_id"] = env.trace_id
    return out
