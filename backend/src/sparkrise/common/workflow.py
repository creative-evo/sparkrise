"""workflow 五件套通用仓储（覆盖 9 模块 × 5 表 = 45 张）。

依据（真库 2026-12-11 反查：6 个已建模块的 5 张表**列结构完全一致**）：

| 表 | 作用 | 关键约束 |
| --- | --- | --- |
| ``{mod}_workflow_run`` | 一次业务运行 | ``uk (tenant, command_id)`` 幂等；``uk (tenant, run_id)`` |
| ``{mod}_workflow_step`` | 运行内步骤 | ``uk (tenant, run_id, step_key, step_version, input_hash)`` |
| ``{mod}_workflow_attempt`` | 每次租约尝试 | ``uk (tenant, run_id, attempt_no)``；``uk (tenant, run_id, lease_epoch)`` |
| ``{mod}_workflow_event`` | 有序事件流 | ``uk (tenant, run_id, seq)`` 连续序号 |
| ``{mod}_workflow_approval`` | 人工审批 | ``uk (tenant, run_id, action_key, input_hash)`` |

## 五个核心设计

### 1. 租约（lease）而非锁

``lease_epoch`` / ``lease_token`` / ``lease_until`` / ``leased_by``。

进程崩溃时不需要人工释放——租约自然过期，别的 worker 可以接。
若用「锁」，进程一死锁就永久悬空。

``lease_epoch`` 单调递增，是**防陈旧 worker 的唯一凭据**：
旧 worker 拿着 epoch=3 回来写结果，而当前已推进到 epoch=5，写入被拒。
``lease_token`` 是 UUID，防止「同一个 epoch 被两个 worker 拿到」。

### 2. 步骤键含 ``input_hash``

``uk (tenant, run_id, step_key, step_version, input_hash)``

同一 run 里同一个 ``step_key`` 可能因为**输入变了**而重跑。
输入没变时必须复用同一行（幂等）；输入变了必须是新行（不能覆盖历史）。

只按 ``(run_id, step_key)`` 唯一就无法表达「同一逻辑步骤的多次不同输入」。

### 3. 事件 ``seq`` 必须连续

``uk (tenant, run_id, seq)`` + ``run.last_event_seq`` 乐观推进。

读事件流时若发现 ``seq`` 有空洞，说明有事件丢失或还在写——
消费方必须**停下来等**，不能跳过空洞继续，否则会基于不完整的状态做决策。

### 4. 审批的 ``input_hash`` 绑定

``uk (tenant, run_id, action_key, input_hash)``

审批的是「**这一次的具体输入**」，不是「这个动作」。
若审批后输入变了（用户改了脚本），旧审批**自动失效**——
因为 ``input_hash`` 对不上，查不到审批记录。

这防止「审批了 A，实际执行 B」。

### 5. 二次预算（``max_steps`` / ``max_tokens`` / ``max_cost``）

run 上有 ``consumed_*`` 累计。**与 ai 模块的预算账户是两回事**：
- ``ai_budget_account``：真金白银，跨 run 共享
- ``workflow_run.max_cost``：单个 run 的准入上限，防一个 run 失控烧钱

两者都要检查——只查账户不查 run 上限，一个病态 run 能吃掉整个月预算。
"""

from __future__ import annotations

import hashlib
import json
import secrets
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import TYPE_CHECKING, Any

from sqlalchemy import text

from sparkrise.common.contracts.errors import (
    ConflictError,
    NotFoundError,
    ReasonCode,
    ValidationError,
)
from sparkrise.common.db import ensure_utc, to_db_naive
from sparkrise.common.db_cas import CasSpec, cas_update
from sparkrise.common.observability.logging import get_logger, log_extra
from sparkrise.common.outbox import OutboxRepository

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

log = get_logger("workflow")

#: 允许的模块（表名前缀）。**白名单防 SQL 注入**——表名是拼接的。
MODULES: frozenset[str] = frozenset(
    {
        "account",
        "asset",
        "plan",
        "production",
        "distribution",
        "insight",
        "viral",
        "ai",
        "conversation",
    }
)

#: run 进入 ``queued`` 后**谁来领走它**：``module → (Celery 任务名, owner, role, lane)``。
#:
#: ## 为什么必须有这张表
#:
#: `03` §3.1 规定 ``queued`` 的下一步是「持有新租约 epoch → running」，也就是
#: **必须有进程真的去领它**。而 ``runtime/scan_ports._scan_due`` 的注释写得很清楚：
#: 「把到期但未领取的 run 保持 queued（**不做领取**）」。于是「写 queued」与
#: 「有人领」之间少了一整条链，全部异步受理停在 ``queued`` 空转。
#:
#: 本表把这条链补上：run 一进 ``queued`` 就在**同一个事务**里写一条 Outbox 事件，
#: 由 control 的投递泵送给 worker。任务名与
#: ``runtime/celery_app.EXTRA_TASK_SPECS`` 一一对应（宿主是模块自己的主队列，
#: 所以**队列数仍是 13**，只多任务名不多队列）。
#:
#: ## 为什么是字面量而不是 import
#:
#: 依赖方向是 ``runtime → common``，``common`` 不许 import ``runtime.celery_app``。
#: 所以这里只放字面量，两边一致性由
#: ``tests/unit/test_run_dispatch.py`` 断言（名字错一个字符 = 任务永远无人消费）。
#:
#: ``account`` / ``ai`` 不在此表：它们没有 workflow 五件套
#: （见 ``runtime/scan_ports.MODULES_WITH_WORKFLOW``），也不产生 run。
RUN_DISPATCH_TASKS: dict[str, tuple[str, str, str, str]] = {
    "asset": ("sr.run.dispatch.asset", "asset", "run", "media"),
    "plan": ("sr.run.dispatch.plan", "plan", "run", "batch"),
    "production": ("sr.run.dispatch.production", "production", "run", "batch"),
    "distribution": (
        "sr.run.dispatch.distribution",
        "distribution",
        "run",
        "integration",
    ),
    "insight": ("sr.run.dispatch.insight", "insight", "run", "batch"),
    "viral": ("sr.run.dispatch.viral", "viral", "run", "batch"),
    "conversation": (
        "sr.run.dispatch.conversation",
        "conversation",
        "run",
        "interactive",
    ),
}

#: run 进入 ``queued`` 时写进 Outbox 的事件类型（`03` §4 列举的业务事件之一）。
#:
#: 消费者是 ``common/run_dispatch.py``：它领租约（``queued → running``）、
#: 记一次 attempt，再把 run 交给该 ``run_type`` 的执行器。
RUN_STATE_CHANGED_EVENT = "RunStateChanged"


def dispatch_target(module: str) -> tuple[str, str, str, str] | None:
    """该模块的派发目标；**没有（account/ai）返回 None**，调用方跳过。"""
    return RUN_DISPATCH_TASKS.get(module)


def task_envelope(
    *,
    owner: str,
    role: str,
    lane: str,
    tenant_id: str,
    run_id: str,
    payload: dict[str, Any],
    workspace_id: str | None = None,
    library_id: str | None = None,
) -> dict[str, Any]:
    """构造**信封即 ``**kwargs``** 的任务消息（``TaskEnvelopeV3`` 的字段集）。

    ## 为什么要单独一个函数

    `common/outbox.py` 的 ``destination`` 是 Celery **任务名**，投递器把
    ``payload`` 原样当 ``kwargs`` 发给 ``runtime.tasks`` 的薄壳；
    薄壳用 ``TaskEnvelopeV3(**kwargs)`` **严格解包**（``extra="forbid"``）。
    于是业务代码如果想「顺手发一条可路由的事件」，就必须自己拼出完整信封
    （``schema_version`` / ``task_id`` / ``owner`` / ``role`` / ``lane`` /
    ``scope`` ...）。

    手拼过一次就会漏字段：漏 ``scope`` 的任务在 worker 侧直接被 pydantic 拒，
    而投递侧看到的是 ``sent`` ——「事件没人消费」被伪装成「投递成功」。
    所以唯一入口放这里，与 :meth:`WorkflowRunRepository.enqueue_dispatch`
    用的是同一个实现（变异：删掉这里的 ``scope`` → 派发链路测试红）。
    """
    return {
        "schema_version": "task.v3",
        "task_id": secrets.token_hex(16),
        "owner": owner,
        "role": role,
        "lane": lane,
        "scope": {
            "tenant_id": tenant_id,
            "workspace_id": workspace_id,
            "library_id": library_id,
        },
        "run_id": run_id,
        "payload": payload,
    }


#: run 状态机——**12 态，取值与 `03` §3.1「运行12态与转换权限」逐字一致**。
#:
#: 早期实现只有 6 态（queued/running/succeeded/failed/cancelled/dead），少了
#: ``created``/``awaiting_reservation``/``waiting_approval``/``retrying``/
#: ``finalizing``/``cancel_requested``/``unknown``。缺这些态的后果不是「少个
#: 字符串」，而是**语义被压缩**：
#:
#: - 没有 ``awaiting_reservation``：点数预约还没确认就进 queued，worker 可能
#:   在预约失败后照样外呼付费供应商；
#: - 没有 ``cancel_requested``：用户点了取消就直接写 ``cancelled``，而契约
#:   明确「cancel_requested 不是 cancelled，不能保证供应商未收费」；
#: - 没有 ``unknown``：供应商副作用不明时只能二选一写成功/失败，都是假事实；
#: - 没有 ``finalizing``：产物登记与点数结算没有落脚点。
RUN_STATUS: frozenset[str] = frozenset(
    {
        "created",
        "awaiting_reservation",
        "queued",
        "running",
        "waiting_approval",
        "retrying",
        "finalizing",
        "cancel_requested",
        "unknown",
        "succeeded",
        "failed",
        "cancelled",
    }
)

#: 内部死信态（**契约 12 态里没有这个值**）。
#:
#: 契约 `retrying` 行写的是「耗尽→finalizing」，`finalizing` 再「确认业务失败
#: 并完成补偿→failed」。也就是说「重试次数耗尽」在契约里最终落在 ``failed``，
#: 用 ``Outbox.dead`` + 告警做运维隔离（`24` §16.3）。
#:
#: 本项目把它实现成一个独立落库值，是为了让运维能一眼区分「该修数据」和
#: 「该重放」；**对外快照按 ``failed`` 呈现**（见 :data:`RUN_STATUS_PUBLIC`）。
#: 它不是第 13 个业务态，不允许出现在任何 API 契约或前端枚举里。
RUN_STATUS_INTERNAL: frozenset[str] = frozenset({"dead"})

#: 允许出现在 wire 上的状态 = 契约 12 态（``dead`` 被排除）。
RUN_STATUS_PUBLIC: frozenset[str] = RUN_STATUS

#: run 终态：进入后不可原地复活（`03` §3.1 最后一行）。``dead`` 是内部终态。
RUN_TERMINAL: frozenset[str] = frozenset(
    {"succeeded", "failed", "cancelled", "dead"}
)

#: 转换表（`03` §3.1 原表逐行搬运）。**不在表里的转换一律拒绝**。
#:
#: | 源 | 允许的下一步 |
#: | --- | --- |
#: | created | awaiting_reservation / queued |
#: | awaiting_reservation | queued / failed / unknown / cancel_requested |
#: | queued | running / cancel_requested |
#: | running | running（阶段成功继续）/ waiting_approval / retrying / finalizing / unknown / cancel_requested |
#: | waiting_approval | queued / finalizing |
#: | retrying | queued / finalizing |
#: | finalizing | succeeded / failed / cancelled / unknown |
#: | cancel_requested | finalizing / unknown |
#: | unknown | queued / running / finalizing（只允许对账器/受控人工） |
#: | succeeded / failed / cancelled | 无（显式新业务操作创建新 run） |
RUN_TRANSITIONS: dict[str, frozenset[str]] = {
    "created": frozenset({"awaiting_reservation", "queued"}),
    "awaiting_reservation": frozenset(
        {"queued", "failed", "unknown", "cancel_requested"}
    ),
    "queued": frozenset({"running", "cancel_requested"}),
    "running": frozenset(
        {
            "running",
            "waiting_approval",
            "retrying",
            "finalizing",
            "unknown",
            "cancel_requested",
        }
    ),
    "waiting_approval": frozenset({"queued", "finalizing"}),
    "retrying": frozenset({"queued", "finalizing"}),
    "finalizing": frozenset({"succeeded", "failed", "cancelled", "unknown"}),
    "cancel_requested": frozenset({"finalizing", "unknown"}),
    "unknown": frozenset({"queued", "running", "finalizing"}),
    "succeeded": frozenset(),
    "failed": frozenset(),
    "cancelled": frozenset(),
    # 内部死信态无出边（运维只能建新 run 重放）
    "dead": frozenset(),
}


#: ``finish`` 允许的终态落库对（源 → 终态）。
#:
#: 契约 `03` §3.1 的主路径是 ``running → finalizing → succeeded``：产物登记
#: 与点数结算必须有落脚点。但**不需要收尾动作**的 run（纯读、无账本、无产物
#: 登记）直接 ``running → succeeded`` 也是契约允许的语义——只是省掉
#: ``finalizing`` 这一跳，而不是「跳过终态校验」。
#:
#: 这里把它写成显式白名单，是为了两边都拦住：
#: - ``queued → succeeded``（没跑就成功）必须拒绝；
#: - ``running → dead`` 之类运维态不得由业务代码写入（``dead`` 只由
#:   :meth:`WorkflowRunRepository.retry_or_dead` 写）。
RUN_FINISH_SOURCES: dict[str, frozenset[str]] = {
    "running": frozenset({"succeeded", "failed", "cancelled"}),
    "finalizing": frozenset({"succeeded", "failed", "cancelled"}),
}


def assert_run_finish(from_status: str, to_status: str) -> str:
    """校验「写终态」这一步是否合法，返回 ``to_status``。

    与 :func:`assert_run_transition` 分开，因为 ``finish`` 是**终态落库**
    （带 ``lease_epoch`` 的写一次），不是控制流的普通转换：它不检查
    ``next_attempt_at``/``lease_until``，只检查「从哪来、到哪去」和 epoch。
    """
    if to_status not in RUN_TERMINAL:
        raise ValidationError(
            message=f"finish 只接受终态，收到 {to_status}；允许 {sorted(RUN_TERMINAL)}",
            reason=ReasonCode.VALIDATION_FAILED,
        )
    allowed = RUN_FINISH_SOURCES.get(from_status)
    if allowed is None or to_status not in allowed:
        raise ConflictError(
            message=(
                f"非法终态写入 {from_status} → {to_status}；"
                f"{from_status} 只允许转为 {sorted(allowed) if allowed else '（不可直接写终态）'}"
            ),
            reason=ReasonCode.REVISION_CONFLICT,
        )
    return to_status


def assert_run_transition(from_status: str, to_status: str) -> str:
    """校验一次 run 状态转换是否被 `03` §3.1 允许，返回 ``to_status``。

    非法转换抛 ``E0005 CONFLICT``——它是「当前状态不允许此操作」，不是参数
    格式错误（E0001）。这个区分很重要：前端对 E0005 的提示是「刷新后核对
    当前状态」，对 E0001 的提示是「检查输入」；把状态冲突报成参数错误会让
    用户去改一个根本没问题的字段。

    终态不可复活也在这里拦住：``succeeded`` 没有任何出边，想再来一次必须
    建新 run（`03` §3.1：「终态不可原地复活；显式新业务操作创建新 run」）。
    """
    known = RUN_STATUS | RUN_STATUS_INTERNAL
    if from_status not in known:
        raise ValidationError(
            message=f"未知 run 状态 {from_status}；允许 {sorted(known)}",
            reason=ReasonCode.VALIDATION_FAILED,
        )
    if to_status not in known:
        raise ValidationError(
            message=f"未知 run 状态 {to_status}；允许 {sorted(known)}",
            reason=ReasonCode.VALIDATION_FAILED,
        )
    allowed = RUN_TRANSITIONS.get(from_status, frozenset())
    if to_status not in allowed:
        if from_status in RUN_TERMINAL:
            raise ConflictError(
                message=(
                    f"run 已处于终态 {from_status}，不能转为 {to_status}；"
                    "需要重做请发起新的业务操作（创建新 run）"
                ),
                reason=ReasonCode.REVISION_CONFLICT,
            )
        raise ConflictError(
            message=(
                f"非法 run 状态转换 {from_status} → {to_status}；"
                f"{from_status} 只允许转到 {sorted(allowed) or '（终态，无出边）'}"
            ),
            reason=ReasonCode.REVISION_CONFLICT,
        )
    return to_status

#: step 状态机
STEP_STATUS: frozenset[str] = frozenset(
    {"pending", "running", "succeeded", "failed", "skipped"}
)

#: attempt 状态
ATTEMPT_STATUS: frozenset[str] = frozenset(
    {"running", "succeeded", "failed", "timeout", "lost"}
)

#: approval 状态
APPROVAL_STATUS: frozenset[str] = frozenset(
    {"pending", "approved", "rejected", "expired", "cancelled"}
)


def _check_module(module: str) -> None:
    if module not in MODULES:
        raise ValidationError(
            message=f"未知模块 {module}；允许 {sorted(MODULES)}",
            reason=ReasonCode.VALIDATION_FAILED,
        )


def _table(module: str, suffix: str) -> str:
    """拼表名。**module 必须过白名单**。"""
    _check_module(module)
    return f"{module}_{suffix}"


def _new_id(prefix: str) -> str:
    return f"{prefix}_{secrets.token_hex(12)}"


def _j(value: Any) -> str:
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        default=lambda o: o.isoformat() if isinstance(o, datetime) else str(o),
    )


def _json_out(raw: Any) -> Any:
    if raw is None:
        return None
    if isinstance(raw, (dict, list, int, float, bool)):
        return raw
    if isinstance(raw, (bytes, bytearray)):
        raw = raw.decode("utf-8", "replace")
    if isinstance(raw, str):
        try:
            return json.loads(raw)
        except Exception:  # noqa: BLE001
            return None
    return None


def _hash32(data: Any) -> bytes:
    """算 32 字节 SHA256。**规范化 JSON 保证同输入同 hash**。"""
    raw = data if isinstance(data, (bytes, bytearray)) else _j(data).encode("utf-8")
    return hashlib.sha256(raw).digest()


class WorkflowRunRepository:
    """运行（``{mod}_workflow_run``）。"""

    def __init__(self, module: str) -> None:
        self.module = module
        self.table = _table(module, "workflow_run")

    async def start(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        run_type: str,
        aggregate_type: str,
        aggregate_id: str,
        aggregate_revision: int,
        command_id: str,
        input_payload: dict,
        max_steps: int,
        max_tokens: int,
        max_cost: Decimal,
        budget_currency: str = "CNY",
        max_attempts: int = 3,
        priority: int = 0,
        deadline_seconds: int = 3600,
        next_attempt_at: datetime | None = None,
        workspace_id: str | None = None,
        library_id: str | None = None,
        business_node_id: str | None = None,
        workflow_version_id: str | None = None,
        input_ref: str | None = None,
        scope_snapshot: dict | None = None,
        access_scope: str = "tenant",
        private_account_id: str | None = None,
        conversation_id: str | None = None,
        requires_reservation: bool = False,
    ) -> dict:
        """建 run。``uk (tenant, command_id)`` 保证幂等。

        ## 初始状态走契约链路，不直接落 ``queued``

        `03` §3.1：``created``「需要点数预约→awaiting_reservation；不收费且
        输入校验完→queued」。所以这里先插 ``created``，再**经转换表**推进到
        ``awaiting_reservation`` 或 ``queued``——这样初始状态也受
        :data:`RUN_TRANSITIONS` 约束，不会出现「一插库就是 queued」这种绕过
        状态机的写法。

        ``requires_reservation=True`` 的 run 停在 ``awaiting_reservation``，
        必须由 :meth:`confirm_reservation` 确认预约后才进 ``queued``，worker
        才领得到。这一步是「点数没冻住就不许外呼付费供应商」的硬闸门。

        ## ``input_hash`` 由服务端从 payload 算

        它参与「这一步的输入是否变了」的判断。若调用方传 hash，
        传错值会让「输入未变」的判定永远成立，步骤永远被复用。

        ## 二次预算必须全都给

        ``max_steps`` / ``max_tokens`` / ``max_cost`` 三者任一缺失都可能
        让一个病态 run 无限跑下去。**不给默认值**，强制调用方想清楚。
        """
        _check_module(self.module)
        if not run_type.strip():
            raise ValidationError(
                message="run_type 不能为空", reason=ReasonCode.VALIDATION_FAILED
            )
        if aggregate_revision < 1:
            raise ValidationError(
                message="aggregate_revision 必须 >= 1",
                reason=ReasonCode.VALIDATION_FAILED,
            )
        if max_steps <= 0 or max_tokens <= 0:
            raise ValidationError(
                message="max_steps / max_tokens 必须 > 0（防病态 run 无限跑）",
                reason=ReasonCode.VALIDATION_FAILED,
            )
        if max_cost < 0:
            raise ValidationError(
                message="max_cost 不能为负", reason=ReasonCode.VALIDATION_FAILED
            )
        if max_attempts <= 0:
            raise ValidationError(
                message="max_attempts 必须 > 0", reason=ReasonCode.VALIDATION_FAILED
            )
        if max_attempts > 32767:
            raise ValidationError(
                message="max_attempts 超过 SMALLINT UNSIGNED 上限",
                reason=ReasonCode.VALIDATION_FAILED,
            )
        cur = budget_currency.strip().upper()
        if len(cur) != 3 or not cur.isalpha():
            raise ValidationError(
                message="budget_currency 必须是 3 位 ISO 4217",
                reason=ReasonCode.VALIDATION_FAILED,
            )

        hashv = _hash32(input_payload)
        now = datetime.now(UTC)
        nxt = next_attempt_at or now

        existing = (
            await session.execute(
                text(
                    f"SELECT run_id, status, revision FROM {self.table} "
                    "WHERE tenant_id = :t AND command_id = :cmd LIMIT 1"
                ),
                {"t": tenant_id, "cmd": command_id},
            )
        ).mappings().first()
        if existing:
            log.info(
                "run 命令重复（幂等命中）",
                extra=log_extra(
                    event_name="workflow.run.idempotent",
                    operation_id=str(existing["run_id"]),
                ),
            )
            return {
                "run_id": str(existing["run_id"]),
                "status": str(existing["status"]),
                "revision": int(existing["revision"]),
                "created": False,
            }

        rid = _new_id("run")
        if aggregate_type == "workflow_run" and not aggregate_id:
            aggregate_id = rid
        await session.execute(
            text(
                f"""
                INSERT INTO {self.table} (
                    run_id, tenant_id, workspace_id, library_id, run_type,
                    aggregate_type, aggregate_id, aggregate_revision, command_id,
                    input_hash, input_ref, workflow_version_id, status, priority,
                    next_attempt_at, deadline_at, max_attempts, current_attempt_no,
                    lease_epoch, lease_token, leased_by, lease_until,
                    cancel_requested_at, last_event_seq, error_code, result_ref,
                    created_at, updated_at, revision,
                    max_steps, max_tokens, consumed_steps, consumed_tokens,
                    max_cost, budget_currency, business_node_id, scope_snapshot,
                    access_scope, private_account_id, conversation_id
                ) VALUES (
                    :rid, :t, :w, :lib, :rtype,
                    :atype, :aid, :arev, :cmd,
                    :ihash, :iref, :wvid, 'created', :prio,
                    :nxt, :deadline, :maxatt, 0,
                    0, NULL, NULL, NULL,
                    NULL, 0, NULL, NULL,
                    :now, :now, 1,
                    :maxsteps, :maxtok, 0, 0,
                    :maxcost, :cur, :node, CAST(:snap AS JSON),
                    :ascope, :paid, :conv
                )
                """
            ),
            {
                "rid": rid,
                "t": tenant_id,
                "w": workspace_id,
                "lib": library_id,
                "rtype": run_type,
                "atype": aggregate_type,
                "aid": aggregate_id,
                "arev": aggregate_revision,
                "cmd": command_id,
                "ihash": hashv,
                "iref": input_ref,
                "wvid": workflow_version_id,
                "prio": priority,
                "nxt": to_db_naive(nxt),
                "deadline": to_db_naive(now + timedelta(seconds=deadline_seconds)),
                "maxatt": max_attempts,
                "now": to_db_naive(now),
                "maxsteps": max_steps,
                "maxtok": max_tokens,
                "maxcost": max_cost,
                "cur": cur,
                "node": business_node_id,
                "snap": _j(scope_snapshot or {}),
                "ascope": access_scope,
                "paid": private_account_id,
                "conv": conversation_id,
            },
        )
        # created → (awaiting_reservation | queued)，经转换表校验
        initial = await self.transition(
            session,
            tenant_id=tenant_id,
            run_id=rid,
            to_status="awaiting_reservation" if requires_reservation else "queued",
        )
        return {
            "run_id": rid,
            "status": initial["status"],
            "revision": initial["revision"],
            "created": True,
        }

    async def transition(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        run_id: str,
        to_status: str,
        from_status: str | None = None,
        lease_epoch: int | None = None,
        expected_revision: int | None = None,
    ) -> dict:
        """状态转换：**先过契约转换表，再做条件更新**。

        ## 三层 fence

        1. **转换表**（:func:`assert_run_transition`）：``finalizing → running``
           这种没在 `03` §3.1 里出现的转换直接拒绝；
        2. **``from_status`` 条件**：并发下另一个 actor 可能已经把状态推走了，
           更新时仍以 ``status = :from`` 为条件，0 行受影响即冲突；
        3. **``lease_epoch`` / ``expected_revision``**（可选）：防陈旧 worker
           用过期租约改状态。

        ``from_status`` 不传时自动读当前值（读-校验-写三步；并发安全靠
        ``WHERE status = :from``，不靠读到的值本身）。
        """
        known = RUN_STATUS | RUN_STATUS_INTERNAL
        if to_status not in known:
            raise ValidationError(
                message=f"未知 run 状态 {to_status}；允许 {sorted(known)}",
                reason=ReasonCode.VALIDATION_FAILED,
            )
        if from_status is not None:
            assert_run_transition(from_status, to_status)
            current = from_status
        else:
            row = (
                await session.execute(
                    text(
                        f"SELECT status FROM {self.table}"
                        f" WHERE tenant_id = :t AND run_id = :rid"
                    ),
                    {"t": tenant_id, "rid": run_id},
                )
            ).mappings().first()
            if not row:
                raise NotFoundError(message="run 不存在")
            current = str(row["status"])
            assert_run_transition(current, to_status)

        now = datetime.now(UTC)
        sql = (
            f"UPDATE {self.table} SET status = :st,"
            f" updated_at = :now, revision = revision + 1"
            f" WHERE tenant_id = :t AND run_id = :rid AND status = :from"
        )
        params: dict[str, Any] = {
            "t": tenant_id,
            "rid": run_id,
            "st": to_status,
            "from": current,
            "now": to_db_naive(now),
        }
        if lease_epoch is not None:
            sql += " AND lease_epoch = :ep"
            params["ep"] = lease_epoch
        if expected_revision is not None:
            sql += " AND revision = :rev"
            params["rev"] = expected_revision
        result = await session.execute(text(sql), params)
        if (result.rowcount or 0) != 1:
            raise ConflictError(
                message=f"run 状态已变化（期望 {current} → {to_status}），请重新读取",
                reason=ReasonCode.REVISION_CONFLICT,
            )
        rev = (
            await session.execute(
                text(
                    f"SELECT revision FROM {self.table}"
                    f" WHERE tenant_id = :t AND run_id = :rid"
                ),
                {"t": tenant_id, "rid": run_id},
            )
        ).scalar_one()
        if to_status == "queued":
            # `03` §3.1：queued 的下一步是「持有新租约 epoch → running」，
            # 所以**进 queued 的同时**必须把「可以领了」这个事实写进 Outbox。
            # 用同一个 session → 与状态转换同一事务：要么两者都提交，
            # 要么都回滚（不会出现「库里有 queued run 但没人知道」）。
            await self.enqueue_dispatch(
                session,
                tenant_id=tenant_id,
                run_id=run_id,
                previous_status=current,
            )
        return {
            "run_id": run_id,
            "previous_status": current,
            "status": to_status,
            "revision": int(rev),
        }

    async def enqueue_dispatch(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        run_id: str,
        previous_status: str | None = None,
        delay_seconds: int = 0,
    ) -> dict | None:
        """写一条 ``RunStateChanged`` Outbox 事件：**「这个 run 可以领了」**。

        ## 为什么是 Outbox 而不是直接 ``send_task``

        业务写库与发消息是两个系统，无法原子。直接在事务里 ``send_task`` 会出现
        「消息发出去了、事务回滚了」——worker 领到一个不存在的 run。写进同库
        Outbox 后由 control 的投递泵发出去（`common/outbox.py` 模块注释）。

        ## 幂等键

        ``(scope_key, aggregate_type, aggregate_id, aggregate_revision, event_type)``
        唯一。这里聚合取 **run 自己**（``aggregate_type='workflow_run'``、
        ``aggregate_id=run_id``、``aggregate_revision=run.revision``）——不能用业务
        聚合（如 ``content_item``）：同一内容重做一次生成时业务 revision 仍是 1，
        第二条事件会被唯一键静默吞掉，run 就永远没人领。

        ## 丢不丢

        同一 revision 重复调用只会插一条（``appended=False``），不是错误：
        转换是条件更新，重复进 queued 时 revision 不同，会自然产生新事件。

        返回 ``{"event_id":..., "appended": bool}``；模块没有派发目标
        （account/ai）时返回 ``None``。
        """
        target = dispatch_target(self.module)
        if target is None:
            log.debug(
                "模块没有 run 派发目标，跳过投递",
                extra=log_extra(
                    event_name="workflow.dispatch.skipped",
                    operation_id=self.module,
                ),
            )
            return None

        task_name, owner, role, lane = target
        row = (
            await session.execute(
                text(
                    f"SELECT run_type, aggregate_type, aggregate_id,"
                    f" aggregate_revision, workspace_id, library_id,"
                    f" business_node_id, status, revision"
                    f"  FROM {self.table} WHERE tenant_id = :t AND run_id = :rid"
                ),
                {"t": tenant_id, "rid": run_id},
            )
        ).mappings().first()
        if row is None:
            raise NotFoundError(message="run 不存在")

        revision = int(row["revision"])
        envelope = task_envelope(
            owner=owner,
            role=role,
            lane=lane,
            tenant_id=tenant_id,
            run_id=run_id,
            workspace_id=row["workspace_id"],
            library_id=row["library_id"],
            payload={
                "run_type": str(row["run_type"]),
                "run_status": str(row["status"]),
                "previous_status": previous_status,
                "aggregate_type": str(row["aggregate_type"]),
                "aggregate_id": str(row["aggregate_id"]),
                "aggregate_revision": int(row["aggregate_revision"]),
            },
        )
        outbox = OutboxRepository(self.module)
        result = await outbox.append(
            session,
            aggregate_type="workflow_run",
            aggregate_id=run_id,
            aggregate_revision=revision,
            event_type=RUN_STATE_CHANGED_EVENT,
            payload=envelope,
            destination=task_name,
            tenant_id=tenant_id,
            workspace_id=row["workspace_id"],
            library_id=row["library_id"],
            business_node_id=row["business_node_id"],
            delay_seconds=delay_seconds,
        )
        log.info(
            "run 已排入派发队列",
            extra=log_extra(
                event_name="workflow.dispatch.enqueued",
                operation_id=run_id,
                safe_reason=f"{task_name},appended={result['appended']}",
            ),
        )
        return result

    async def confirm_reservation(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        run_id: str,
        reserved: bool = True,
    ) -> dict:
        """``awaiting_reservation`` → ``queued``（预约成功）或 ``failed``。

        `03` §3.1：``awaiting_reservation``「确认预约→queued；确认失败→failed；
        结果未明→unknown」。点数没冻住就进 ``queued`` 会让 worker 拿着一个
        没预算的 run 去调付费供应商——所以这条路径必须由点数账本的真实结果
        驱动，不能默认 ``reserved=True`` 就从调用方猜。
        """
        return await self.transition(
            session,
            tenant_id=tenant_id,
            run_id=run_id,
            from_status="awaiting_reservation",
            to_status="queued" if reserved else "failed",
        )

    async def acquire_lease(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        run_id: str,
        worker_id: str,
        lease_seconds: int = 120,
    ) -> dict:
        """领取租约。**返回新的 lease_epoch / lease_token**。

        ## 条件更新的三个条件缺一不可

        | 条件 | 防什么 |
        | --- | --- |
        | ``status IN ('queued','retrying')`` | 别人正在跑时不能抢；``retrying`` 到期即等价 queued |
        | ``next_attempt_at <= now`` | 退避期内不能提前重试 |
        | ``lease_until IS NULL OR lease_until < now`` | 上一个 worker 还活着时不能抢 |

        ``lease_epoch = lease_epoch + 1`` 使旧 worker 的回写必然失配。

        ``retrying`` 到期的 run 在这里**同一句 UPDATE 内先落到契约的
        ``queued`` 语义再进 ``running``**——两条边
        （``retrying → queued → running``）原子完成，所以没有跳过
        :data:`RUN_TRANSITIONS` 里的任何一跳，也不存在「retrying 直接
        running」这种契约外转换对外可见。

        ## 返回 ``stale_epoch`` 信息

        调用方拿到 ``lease_epoch`` 后，后续所有写都要带它。
        """
        if lease_seconds <= 0:
            raise ValidationError(
                message="lease_seconds 必须 > 0", reason=ReasonCode.VALIDATION_FAILED
            )
        if not worker_id.strip():
            raise ValidationError(
                message="worker_id 不能为空", reason=ReasonCode.VALIDATION_FAILED
            )

        token = _new_id("lease")[:36].ljust(36, "0")
        now = datetime.now(UTC)
        result = await session.execute(
            text(
                f"""
                UPDATE {self.table}
                   SET status = 'running',
                       lease_epoch = lease_epoch + 1,
                       lease_token = :tok,
                       leased_by = :wid,
                       lease_until = :until,
                       current_attempt_no = current_attempt_no + 1,
                       updated_at = :now,
                       revision = revision + 1
                 WHERE tenant_id = :t AND run_id = :rid
                   AND status IN ('queued', 'retrying')
                   AND next_attempt_at <= :now
                   AND (lease_until IS NULL OR lease_until < :now)
                """
            ),
            {
                "t": tenant_id,
                "rid": run_id,
                "tok": token,
                "wid": worker_id,
                "until": to_db_naive(now + timedelta(seconds=lease_seconds)),
                "now": to_db_naive(now),
            },
        )
        if (result.rowcount or 0) != 1:
            raise ConflictError(
                message="run 不可领取（已在运行、未到重试时间、或租约未过期）",
                reason=ReasonCode.REVISION_CONFLICT,
            )

        row = (
            await session.execute(
                text(
                    f"SELECT lease_epoch, current_attempt_no, max_steps,"
                    f" max_tokens, consumed_steps, consumed_tokens, max_cost,"
                    f" budget_currency, deadline_at"
                    f"  FROM {self.table} WHERE tenant_id = :t AND run_id = :rid"
                ),
                {"t": tenant_id, "rid": run_id},
            )
        ).mappings().first()
        return {
            "run_id": run_id,
            "lease_epoch": int(row["lease_epoch"]),
            "lease_token": token,
            "attempt_no": int(row["current_attempt_no"]),
            "max_steps": int(row["max_steps"]),
            "max_tokens": int(row["max_tokens"]),
            "consumed_steps": int(row["consumed_steps"]),
            "consumed_tokens": int(row["consumed_tokens"]),
            "max_cost": Decimal(str(row["max_cost"])),
            "budget_currency": str(row["budget_currency"]),
            "deadline_at": ensure_utc(row["deadline_at"]),
        }

    async def renew_lease(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        run_id: str,
        lease_epoch: int,
        worker_id: str,
        lease_seconds: int = 120,
    ) -> None:
        """续租。**必须带 epoch 与 worker_id**。

        epoch 保证续的是自己那一次；worker_id 防「同一 epoch 被两个
        worker 拿到」的极端情况（理论上不该发生，但校验成本极低）。
        """
        now = datetime.now(UTC)
        result = await session.execute(
            text(
                f"UPDATE {self.table} SET lease_until = :until, updated_at = :now,"
                f" revision = revision + 1"
                f" WHERE tenant_id = :t AND run_id = :rid"
                f"   AND lease_epoch = :ep AND leased_by = :wid AND status = 'running'"
            ),
            {
                "t": tenant_id,
                "rid": run_id,
                "ep": lease_epoch,
                "wid": worker_id,
                "until": to_db_naive(now + timedelta(seconds=lease_seconds)),
                "now": to_db_naive(now),
            },
        )
        if (result.rowcount or 0) != 1:
            raise ConflictError(
                message="续租失败：租约已过期或被他人接管",
                reason=ReasonCode.REVISION_CONFLICT,
            )

    async def finish(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        run_id: str,
        lease_epoch: int,
        status: str,
        result_ref: str | None = None,
        error_code: str | None = None,
        from_status: str = "running",
    ) -> None:
        """终态收尾。**带 ``lease_epoch`` 防陈旧 worker 覆盖**。

        典型场景：worker A 租约超时被判 lost，worker B 接管并已成功。
        此时 A 才跑完回来写 ``succeeded``——若不带 epoch 校验，
        会覆盖 B 的结果（虽然都是 succeeded，但 result_ref 不同）。

        ``from_status`` 默认 ``running``（无收尾动作的 run）；产物登记/点数
        结算过的 run 走 ``finalizing → succeeded``，见 :data:`RUN_FINISH_SOURCES`。
        """
        assert_run_finish(from_status, status)
        now = datetime.now(UTC)
        result = await session.execute(
            text(
                f"UPDATE {self.table} SET status = :st, result_ref = :rref,"
                f" error_code = :ec, lease_until = NULL, lease_token = NULL,"
                f" updated_at = :now, revision = revision + 1"
                f" WHERE tenant_id = :t AND run_id = :rid"
                f"   AND lease_epoch = :ep AND status = :fst"
            ),
            {
                "t": tenant_id,
                "rid": run_id,
                "st": status,
                "rref": result_ref,
                "ec": error_code,
                "ep": lease_epoch,
                "fst": from_status,
                "now": to_db_naive(now),
            },
        )
        if (result.rowcount or 0) != 1:
            raise ConflictError(
                message="run 已结束或本次租约已过期",
                reason=ReasonCode.REVISION_CONFLICT,
            )

    async def defer_external(
        self, session: AsyncSession, *, tenant_id: str, run_id: str, lease_epoch: int,
        deadline_at: datetime, delay_seconds: int, reconcile: bool = False,
    ) -> str:
        """Release a live lease. Ordinary polls are bounded by the original deadline."""
        now = datetime.now(UTC)
        nxt = now + timedelta(seconds=delay_seconds)
        if delay_seconds <= 0:
            raise ValueError("poll delay must be positive")
        stop = reconcile or nxt >= ensure_utc(deadline_at)
        target = "unknown" if stop else "retrying"
        assert_run_transition("running", target)
        updated = await session.execute(text(
            f"UPDATE {self.table} SET status=:st, next_attempt_at=:nxt, lease_until=NULL, "
            "lease_token=NULL, updated_at=:now, revision=revision+1, error_code=:err "
            "WHERE tenant_id=:t AND run_id=:rid AND status='running' AND lease_epoch=:ep "
            "AND lease_until > :now"
        ), dict(st=target, nxt=to_db_naive(now if stop else nxt), now=to_db_naive(now),
                err="EXTERNAL_UNKNOWN" if stop else None, t=tenant_id, rid=run_id, ep=lease_epoch))
        if updated.rowcount != 1:
            raise ConflictError(message="等待外部任务时租约已变化", reason=ReasonCode.REVISION_CONFLICT)
        if not stop:
            await self.enqueue_dispatch(session, tenant_id=tenant_id, run_id=run_id,
                                        previous_status="running", delay_seconds=delay_seconds)
        return target

    async def retry_or_dead(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        run_id: str,
        lease_epoch: int,
        error_code: str,
        delay_seconds: int = 30,
    ) -> dict:
        """失败后退避重试；超过 ``max_attempts`` 转 ``dead``。

        ## 重试落 ``retrying`` 而不是直接 ``queued``

        `03` §3.1：``retrying``「到期且预算/次数允许→queued；耗尽→finalizing」。
        退避窗口里把 run 标成 ``queued`` 会让「可领取」和「还在等退避」混成
        一个状态，扫描器只能靠 ``next_attempt_at`` 猜——一旦某处漏判时间，
        就会提前重试，对供应商形成双倍调用。所以退避期落 ``retrying``，
        到期后由领取路径（``acquire_lease`` 接受 both）自然接上。

        ## ``dead`` 而非 ``failed``

        ``failed`` = 业务上失败，重试也没用（如「素材不存在」）。
        ``dead`` = 重试次数耗尽，需要人介入。

        两者混为一谈会让运维无法区分「该修数据」和「该重放」。
        ``dead`` 不是契约的 12 态之一（见 :data:`RUN_STATUS_INTERNAL`）。
        """
        now = datetime.now(UTC)
        row = (
            await session.execute(
                text(
                    f"SELECT current_attempt_no, max_attempts FROM {self.table}"
                    f" WHERE tenant_id = :t AND run_id = :rid"
                ),
                {"t": tenant_id, "rid": run_id},
            )
        ).mappings().first()
        if not row:
            raise NotFoundError(message="run 不存在")
        exhausted = int(row["current_attempt_no"]) >= int(row["max_attempts"])
        # 耗尽 = 契约 retrying 行的「耗尽→finalizing」在**无产物/无结算**场景
        # 的退化落点（直接 failed 系列的运维标记 dead）
        target = "dead" if exhausted else "retrying"
        nxt = now if exhausted else now + timedelta(seconds=delay_seconds)

        result = await session.execute(
            text(
                f"UPDATE {self.table} SET status = :st, error_code = :ec,"
                f" next_attempt_at = :nxt, lease_until = NULL, lease_token = NULL,"
                f" updated_at = :now, revision = revision + 1"
                f" WHERE tenant_id = :t AND run_id = :rid"
                f"   AND lease_epoch = :ep AND status = 'running'"
            ),
            {
                "t": tenant_id,
                "rid": run_id,
                "st": target,
                "ec": error_code[:32],
                "nxt": to_db_naive(nxt),
                "ep": lease_epoch,
                "now": to_db_naive(now),
            },
        )
        if (result.rowcount or 0) != 1:
            raise ConflictError(
                message="run 已结束或本次租约已过期", reason=ReasonCode.REVISION_CONFLICT
            )
        return {"status": target, "exhausted": exhausted, "next_attempt_at": nxt}

    async def consume_budget(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        run_id: str,
        lease_epoch: int,
        steps: int = 0,
        tokens: int = 0,
        cost: Decimal = Decimal("0"),
    ) -> dict:
        """累加消耗并**校验二次预算**。

        ## 这是 run 级的止损闸门

        ``ai_budget_account`` 管的是「这个租户这个月还能花多少」，
        是跨 run 的共享池。但一个病态 run（循环调用、prompt 爆炸）
        可能在账户还有余额的情况下把整月额度吃光。

        ``consumed + new <= max_*`` 保证单个 run 不吃超过自己的份额。
        """
        if steps < 0 or tokens < 0 or cost < 0:
            raise ValidationError(
                message="消耗量不能为负", reason=ReasonCode.VALIDATION_FAILED
            )
        now = datetime.now(UTC)
        result = await session.execute(
            text(
                f"""
                UPDATE {self.table}
                   SET consumed_steps = consumed_steps + :ds,
                       consumed_tokens = consumed_tokens + :dt,
                       updated_at = :now,
                       revision = revision + 1
                 WHERE tenant_id = :t AND run_id = :rid
                   AND lease_epoch = :ep AND status = 'running'
                   AND consumed_steps + :ds <= max_steps
                   AND consumed_tokens + :dt <= max_tokens
                """
            ),
            {
                "t": tenant_id,
                "rid": run_id,
                "ep": lease_epoch,
                "ds": steps,
                "dt": tokens,
                "now": to_db_naive(now),
            },
        )
        if (result.rowcount or 0) != 1:
            raise ConflictError(
                message="run 预算超限（max_steps / max_tokens）或租约已过期",
                reason=ReasonCode.BUDGET_EXCEEDED,
            )
        row = (
            await session.execute(
                text(
                    f"SELECT consumed_steps, consumed_tokens, max_steps, max_tokens"
                    f"  FROM {self.table} WHERE tenant_id = :t AND run_id = :rid"
                ),
                {"t": tenant_id, "rid": run_id},
            )
        ).mappings().first()
        return {
            "consumed_steps": int(row["consumed_steps"]),
            "consumed_tokens": int(row["consumed_tokens"]),
            "remaining_steps": int(row["max_steps"]) - int(row["consumed_steps"]),
            "remaining_tokens": int(row["max_tokens"]) - int(row["consumed_tokens"]),
        }

    async def get(
        self, session: AsyncSession, *, tenant_id: str, run_id: str
    ) -> dict | None:
        row = (
            await session.execute(
                text(f"SELECT * FROM {self.table} WHERE tenant_id = :t AND run_id = :rid"),
                {"t": tenant_id, "rid": run_id},
            )
        ).mappings().first()
        if not row:
            return None
        d = dict(row)
        d["scope_snapshot"] = _json_out(d.get("scope_snapshot"))
        d["input_hash"] = (
            bytes(d["input_hash"]).hex() if d.get("input_hash") else None
        )
        for k in ("next_attempt_at", "deadline_at", "lease_until",
                  "created_at", "updated_at", "cancel_requested_at"):
            if d.get(k) is not None:
                d[k] = ensure_utc(d[k])
        return d

    async def list_due(
        self, session: AsyncSession, *, limit: int = 50
    ) -> list[dict]:
        """列出到期待处理的 run（control 扫描用）。

        用 ``idx (status, next_attempt_at, priority, run_id)`` 命中。
        退避中的 ``retrying`` 到期后与 ``queued`` 同等可领取。
        """
        rows = (
            await session.execute(
                text(
                    f"SELECT tenant_id, run_id, run_type, priority, next_attempt_at"
                    f"  FROM {self.table}"
                    f" WHERE status IN ('queued', 'retrying')"
                    f"   AND next_attempt_at <= :now"
                    f" ORDER BY priority DESC, next_attempt_at, run_id"
                    f" LIMIT :lim"
                ),
                {"now": to_db_naive(datetime.now(UTC)), "lim": int(limit)},
            )
        ).mappings().all()
        return [
            {**dict(r), "next_attempt_at": ensure_utc(r["next_attempt_at"])}
            for r in rows
        ]

    async def reap_expired_leases(
        self, session: AsyncSession, *, limit: int = 50
    ) -> int:
        """回收过期租约（把 ``running`` 且租约已过期的转回 ``queued``）。

        **只回收租约过期的**，不动仍活跃的。转回 queued 后
        ``lease_epoch`` 保持不变，等下一个 worker 领取时再 +1。

        **回收后同事务补写 ``RunStateChanged`` 派发事件**：否则被回收的 run
        停在 ``queued``，没有任何投递信号触发 ``handle_run_dispatch`` →
        ``acquire_lease``，会永久卡住。``enqueue_dispatch`` 内部会重新读
        ``revision``/``status``，故能正确取到 +1 后的 revision 与 ``queued``。

        返回受影响行数。
        """
        now = datetime.now(UTC)
        rows = (
            await session.execute(
                text(
                    f"SELECT tenant_id, run_id FROM {self.table}"
                    f" WHERE status = 'running' AND lease_until < :now"
                    f" LIMIT {int(limit)}"
                ),
                {"now": to_db_naive(now)},
            )
        ).mappings().all()
        n = 0
        for r in rows:
            result = await session.execute(
                text(
                    f"UPDATE {self.table} SET status = 'queued', lease_token = NULL,"
                    f" leased_by = NULL, lease_until = NULL,"
                    f" updated_at = :now, revision = revision + 1"
                    f" WHERE tenant_id = :t AND run_id = :rid AND status = 'running'"
                ),
                {
                    "t": r["tenant_id"],
                    "rid": r["run_id"],
                    "now": to_db_naive(now),
                },
            )
            if (result.rowcount or 0) != 1:
                # 并发下已被别的 scanner/worker 处理，跳过
                continue
            await self.enqueue_dispatch(
                session,
                tenant_id=str(r["tenant_id"]),
                run_id=str(r["run_id"]),
                previous_status="running",
            )
            n += 1
        if n:
            log.warning(
                "回收过期租约",
                extra=log_extra(
                    event_name="workflow.lease.reaped", safe_reason=str(n)
                ),
            )
        return n


class WorkflowStepRepository:
    """步骤（``{mod}_workflow_step``）。"""

    def __init__(self, module: str) -> None:
        self.module = module
        self.table = _table(module, "workflow_step")

    async def upsert(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        run_id: str,
        step_key: str,
        step_version: str,
        input_payload: dict,
        workspace_id: str | None = None,
        library_id: str | None = None,
        business_node_id: str | None = None,
        input_snapshot: dict | None = None,
    ) -> dict:
        """建或复用步骤。

        ## ``input_hash`` 参与唯一键

        ``(tenant, run_id, step_key, step_version, input_hash)``

        同一 run 同一 ``step_key`` 因输入变化重跑时，**必须新建一行**
        而不是覆盖——否则历史输入与结果对不上，无法复现。

        因此这里**不做 upsert 覆盖**，只做「查存在则返回，否则插入」。
        """
        if not step_key.strip():
            raise ValidationError(
                message="step_key 不能为空", reason=ReasonCode.VALIDATION_FAILED
            )
        if not step_version.strip():
            raise ValidationError(
                message="step_version 不能为空", reason=ReasonCode.VALIDATION_FAILED
            )
        hashv = _hash32(input_payload)

        existing = (
            await session.execute(
                text(
                    f"SELECT step_id, status, result_ref, revision FROM {self.table}"
                    f" WHERE tenant_id = :t AND run_id = :rid AND step_key = :sk"
                    f"   AND step_version = :sv AND input_hash = :ih"
                    f" LIMIT 1"
                ),
                {
                    "t": tenant_id, "rid": run_id, "sk": step_key,
                    "sv": step_version, "ih": hashv,
                },
            )
        ).mappings().first()
        if existing:
            return {
                "step_id": str(existing["step_id"]),
                "status": str(existing["status"]),
                "result_ref": existing["result_ref"],
                "revision": int(existing["revision"]),
                "created": False,
            }

        sid = _new_id("step")
        now = datetime.now(UTC)
        await session.execute(
            text(
                f"""
                INSERT INTO {self.table} (
                    step_id, tenant_id, workspace_id, library_id, run_id,
                    step_key, step_version, input_hash, input_snapshot, status,
                    result_ref, model_version_id, provider_call_id,
                    completed_lease_epoch, error_code,
                    created_at, updated_at, revision, business_node_id
                ) VALUES (
                    :sid, :t, :w, :lib, :rid,
                    :sk, :sv, :ih, CAST(:isnap AS JSON), 'pending',
                    NULL, NULL, NULL,
                    NULL, NULL,
                    :now, :now, 1, :node
                )
                """
            ),
            {
                "sid": sid,
                "t": tenant_id,
                "w": workspace_id,
                "lib": library_id,
                "rid": run_id,
                "sk": step_key,
                "sv": step_version,
                "ih": hashv,
                "isnap": _j(input_snapshot or {}),
                "now": to_db_naive(now),
                "node": business_node_id,
            },
        )
        return {
            "step_id": sid,
            "status": "pending",
            "result_ref": None,
            "revision": 1,
            "created": True,
        }

    async def start(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        step_id: str,
        model_version_id: str | None = None,
        provider_call_id: str | None = None,
    ) -> None:
        """``pending`` → ``running``。"""
        assignments: dict[str, Any] = {"status": "running"}
        if model_version_id is not None:
            assignments["model_version_id"] = model_version_id
        if provider_call_id is not None:
            assignments["provider_call_id"] = provider_call_id
        spec = CasSpec(
            table=self.table,
            scope={"tenant_id": tenant_id, "step_id": step_id},
            assignments=assignments,
            extra_where=["status = 'pending'"],
        )
        await cas_update(
            session, spec, expected_revision=await self._rev(session, tenant_id, step_id),
            conflict_message="步骤不是 pending 状态或已被修改",
        )

    async def finish(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        step_id: str,
        lease_epoch: int,
        status: str,
        result_ref: str | None = None,
        error_code: str | None = None,
    ) -> None:
        """收尾。``completed_lease_epoch`` 记录是哪一次租约完成的。"""
        if status not in {"succeeded", "failed", "skipped"}:
            raise ValidationError(
                message=f"finish 只接受 succeeded/failed/skipped，收到 {status}",
                reason=ReasonCode.VALIDATION_FAILED,
            )
        spec = CasSpec(
            table=self.table,
            scope={"tenant_id": tenant_id, "step_id": step_id},
            assignments={
                "status": status,
                "result_ref": result_ref,
                "error_code": error_code,
                "completed_lease_epoch": lease_epoch,
            },
            extra_where=["status = 'running'"],
        )
        await cas_update(
            session, spec, expected_revision=await self._rev(session, tenant_id, step_id),
            conflict_message="步骤不是 running 状态或已被修改",
        )

    async def _rev(
        self, session: AsyncSession, tenant_id: str, step_id: str
    ) -> int:
        rev = (
            await session.execute(
                text(
                    f"SELECT revision FROM {self.table}"
                    f" WHERE tenant_id = :t AND step_id = :sid"
                ),
                {"t": tenant_id, "sid": step_id},
            )
        ).scalar()
        if rev is None:
            raise NotFoundError(message="步骤不存在")
        return int(rev)

    async def list_for_run(
        self, session: AsyncSession, *, tenant_id: str, run_id: str
    ) -> list[dict]:
        rows = (
            await session.execute(
                text(
                    f"SELECT step_id, step_key, step_version, status, result_ref,"
                    f" model_version_id, provider_call_id, completed_lease_epoch,"
                    f" error_code, created_at"
                    f"  FROM {self.table} WHERE tenant_id = :t AND run_id = :rid"
                    f" ORDER BY created_at"
                ),
                {"t": tenant_id, "rid": run_id},
            )
        ).mappings().all()
        return [{**dict(r), "created_at": ensure_utc(r["created_at"])} for r in rows]


class WorkflowAttemptRepository:
    """尝试（``{mod}_workflow_attempt``）。"""

    def __init__(self, module: str) -> None:
        self.module = module
        self.table = _table(module, "workflow_attempt")

    async def begin(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        run_id: str,
        attempt_no: int,
        lease_epoch: int,
        lease_token: str,
        worker_id: str,
        workspace_id: str | None = None,
        library_id: str | None = None,
        business_node_id: str | None = None,
    ) -> dict:
        """开一次尝试。

        ``uk (tenant, run_id, attempt_no)`` 与 ``uk (tenant, run_id, lease_epoch)``
        双保险：同一 attempt_no 不能开两次，同一 epoch 也不能。
        """
        if attempt_no < 1:
            raise ValidationError(
                message="attempt_no 必须 >= 1", reason=ReasonCode.VALIDATION_FAILED
            )
        aid = _new_id("att")
        now = datetime.now(UTC)
        await session.execute(
            text(
                f"""
                INSERT INTO {self.table} (
                    attempt_id, tenant_id, workspace_id, library_id, run_id,
                    attempt_no, lease_epoch, lease_token, worker_id, status,
                    started_at, heartbeat_at, finished_at, provider_ref,
                    error_code, created_at, updated_at, revision,
                    safe_error, business_node_id
                ) VALUES (
                    :aid, :t, :w, :lib, :rid,
                    :ano, :ep, :tok, :wid, 'running',
                    :now, :now, NULL, NULL,
                    NULL, :now, :now, 1,
                    NULL, :node
                )
                """
            ),
            {
                "aid": aid,
                "t": tenant_id,
                "w": workspace_id,
                "lib": library_id,
                "rid": run_id,
                "ano": attempt_no,
                "ep": lease_epoch,
                "tok": lease_token,
                "wid": worker_id,
                "now": to_db_naive(now),
                "node": business_node_id,
            },
        )
        return {"attempt_id": aid, "status": "running", "revision": 1}

    async def heartbeat(
        self, session: AsyncSession, *, tenant_id: str, attempt_id: str
    ) -> None:
        """心跳。``idx (status, heartbeat_at)`` 用于发现失联尝试。"""
        now = datetime.now(UTC)
        result = await session.execute(
            text(
                f"UPDATE {self.table} SET heartbeat_at = :now, updated_at = :now,"
                f" revision = revision + 1"
                f" WHERE tenant_id = :t AND attempt_id = :aid AND status = 'running'"
            ),
            {"t": tenant_id, "aid": attempt_id, "now": to_db_naive(now)},
        )
        if (result.rowcount or 0) != 1:
            raise ConflictError(
                message="尝试已结束或不存在", reason=ReasonCode.REVISION_CONFLICT
            )

    async def finish(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        attempt_id: str,
        status: str,
        error_code: str | None = None,
        safe_error: str | None = None,
        provider_ref: dict | None = None,
    ) -> None:
        """收尾。``safe_error`` 必须脱敏（不能含密钥/URL 签名）。

        ``error_code`` 是 32 字符内的枚举码；``safe_error`` 是
        给运维看的一句话（截断 1024）。两者分开，避免把长错误串
        塞进枚举列。
        """
        if status not in ATTEMPT_STATUS:
            raise ValidationError(
                message=f"非法 attempt status {status}；允许 {sorted(ATTEMPT_STATUS)}",
                reason=ReasonCode.VALIDATION_FAILED,
            )
        if status == "running":
            raise ValidationError(
                message="finish 不能设为 running",
                reason=ReasonCode.VALIDATION_FAILED,
            )
        now = datetime.now(UTC)
        result = await session.execute(
            text(
                f"UPDATE {self.table} SET status = :st, finished_at = :now,"
                f" error_code = :ec, safe_error = :se,"
                f" provider_ref = CAST(:pref AS JSON),"
                f" updated_at = :now, revision = revision + 1"
                f" WHERE tenant_id = :t AND attempt_id = :aid AND status = 'running'"
            ),
            {
                "t": tenant_id,
                "aid": attempt_id,
                "st": status,
                "ec": error_code[:32] if error_code else None,
                "se": safe_error[:1024] if safe_error else None,
                "pref": _j(provider_ref) if provider_ref else None,
                "now": to_db_naive(now),
            },
        )
        if (result.rowcount or 0) != 1:
            raise ConflictError(
                message="尝试已结束或不存在", reason=ReasonCode.REVISION_CONFLICT
            )

    async def list_lost(
        self,
        session: AsyncSession,
        *,
        heartbeat_timeout_seconds: int = 300,
        limit: int = 50,
    ) -> list[dict]:
        """找出心跳超时的尝试（``status='running'`` 但很久没心跳）。

        这些是「worker 死了但没来得及写终态」的记录，
        回收后应把对应 run 也转回 queued。
        """
        threshold = datetime.now(UTC) - timedelta(seconds=heartbeat_timeout_seconds)
        rows = (
            await session.execute(
                text(
                    f"SELECT attempt_id, run_id, lease_epoch, worker_id, heartbeat_at"
                    f"  FROM {self.table}"
                    f" WHERE status = 'running' AND heartbeat_at < :th"
                    f" ORDER BY heartbeat_at LIMIT :lim"
                ),
                {"th": to_db_naive(threshold), "lim": int(limit)},
            )
        ).mappings().all()
        return [
            {**dict(r), "heartbeat_at": ensure_utc(r["heartbeat_at"])} for r in rows
        ]

    async def mark_lost(
        self, session: AsyncSession, *, tenant_id: str, attempt_id: str
    ) -> None:
        """把失联尝试标 ``lost``。"""
        now = datetime.now(UTC)
        result = await session.execute(
            text(
                f"UPDATE {self.table} SET status = 'lost', finished_at = :now,"
                f" updated_at = :now, revision = revision + 1"
                f" WHERE tenant_id = :t AND attempt_id = :aid AND status = 'running'"
            ),
            {"t": tenant_id, "aid": attempt_id, "now": to_db_naive(now)},
        )
        if (result.rowcount or 0) != 1:
            raise ConflictError(
                message="尝试已结束或不存在", reason=ReasonCode.REVISION_CONFLICT
            )


class WorkflowEventRepository:
    """事件流（``{mod}_workflow_event``）。"""

    def __init__(self, module: str) -> None:
        self.module = module
        self.table = _table(module, "workflow_event")
        self.run_table = _table(module, "workflow_run")

    async def append(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        run_id: str,
        event_type: str,
        payload: dict,
        aggregate_revision: int,
        trace_id: str,
        attempt_no: int | None = None,
        schema_version: int = 1,
        occurred_at: datetime | None = None,
        workspace_id: str | None = None,
        library_id: str | None = None,
        business_node_id: str | None = None,
    ) -> dict:
        """追加事件，``seq`` **由 run 的 ``last_event_seq`` 原子推进**。

        ## 为什么用 run 上的计数器而不是 ``MAX(seq)+1``

        ``MAX(seq)+1`` 在并发下会取到同一个值，撞 ``uk (tenant, run_id, seq)``。
        而 ``UPDATE ... SET last_event_seq = last_event_seq + 1`` 是原子的，
        数据库保证同一 run 的 seq 不重。

        ## 顺序

        1. 先原子推进 ``run.last_event_seq`` 并读回新值
        2. 再用该值插事件

        反过来（先插事件再推计数器）会拿不到 seq。
        """
        if not event_type.strip():
            raise ValidationError(
                message="event_type 不能为空", reason=ReasonCode.VALIDATION_FAILED
            )
        if aggregate_revision < 1:
            raise ValidationError(
                message="aggregate_revision 必须 >= 1",
                reason=ReasonCode.VALIDATION_FAILED,
            )
        now = datetime.now(UTC)

        advanced = await session.execute(
            text(
                f"UPDATE {self.run_table}"
                f"   SET last_event_seq = last_event_seq + 1, updated_at = :now"
                f" WHERE tenant_id = :t AND run_id = :rid"
            ),
            {"t": tenant_id, "rid": run_id, "now": to_db_naive(now)},
        )
        if (advanced.rowcount or 0) != 1:
            raise NotFoundError(message="run 不存在")

        seq = (
            await session.execute(
                text(
                    f"SELECT last_event_seq FROM {self.run_table}"
                    f" WHERE tenant_id = :t AND run_id = :rid"
                ),
                {"t": tenant_id, "rid": run_id},
            )
        ).scalar_one()

        eid = _new_id("evt")
        await session.execute(
            text(
                f"""
                INSERT INTO {self.table} (
                    event_id, tenant_id, workspace_id, library_id, run_id,
                    seq, event_type, schema_version, attempt_no,
                    aggregate_revision, payload, trace_id, occurred_at,
                    created_at, updated_at, revision, business_node_id
                ) VALUES (
                    :eid, :t, :w, :lib, :rid,
                    :seq, :etype, :sver, :ano,
                    :arev, CAST(:payload AS JSON), :trace, :occ,
                    :now, :now, 1, :node
                )
                """
            ),
            {
                "eid": eid,
                "t": tenant_id,
                "w": workspace_id,
                "lib": library_id,
                "rid": run_id,
                "seq": int(seq),
                "etype": event_type,
                "sver": schema_version,
                "ano": attempt_no,
                "arev": aggregate_revision,
                "payload": _j(payload),
                "trace": trace_id,
                "occ": to_db_naive(occurred_at or now),
                "now": to_db_naive(now),
                "node": business_node_id,
            },
        )
        return {"event_id": eid, "seq": int(seq)}

    async def replay_from(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        run_id: str,
        from_seq: int = 1,
        limit: int = 1000,
    ) -> list[dict]:
        """按 seq 升序重放事件。

        **调用方必须校验 seq 连续**：若出现空洞，说明有事件丢失，
        不能跳过空洞继续，否则会基于不完整状态做决策。
        这里把 ``expected_seq`` 一并返回，方便调用方比对。
        """
        rows = (
            await session.execute(
                text(
                    f"SELECT event_id, seq, event_type, schema_version, attempt_no,"
                    f" aggregate_revision, payload, trace_id, occurred_at"
                    f"  FROM {self.table}"
                    f" WHERE tenant_id = :t AND run_id = :rid AND seq >= :fs"
                    f" ORDER BY seq LIMIT :lim"
                ),
                {"t": tenant_id, "rid": run_id, "fs": int(from_seq), "lim": int(limit)},
            )
        ).mappings().all()
        return [
            {
                **dict(r),
                "payload": _json_out(r["payload"]),
                "occurred_at": ensure_utc(r["occurred_at"]),
            }
            for r in rows
        ]

    @staticmethod
    def check_contiguous(events: list[dict], *, from_seq: int = 1) -> dict:
        """校验 seq 连续。

        返回 ``{"ok": bool, "missing": [...], "last_seq": int}``。
        """
        expected = from_seq
        missing: list[int] = []
        for e in events:
            s = int(e["seq"])
            while expected < s:
                missing.append(expected)
                expected += 1
            expected = s + 1
        return {
            "ok": not missing,
            "missing": missing,
            "last_seq": int(events[-1]["seq"]) if events else from_seq - 1,
        }


class WorkflowApprovalRepository:
    """审批（``{mod}_workflow_approval``）。"""

    def __init__(self, module: str) -> None:
        self.module = module
        self.table = _table(module, "workflow_approval")

    async def request(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        run_id: str,
        action_key: str,
        input_payload: dict,
        input_revision: int,
        requested_by: str,
        ttl_seconds: int = 3600,
        workspace_id: str | None = None,
        library_id: str | None = None,
        business_node_id: str | None = None,
    ) -> dict:
        """发起审批。

        ## ``input_hash`` 绑定的意义

        ``uk (tenant, run_id, action_key, input_hash)``

        审批的是「**这一次的具体输入**」，不是「这个动作」。
        用户改了脚本后再执行，``input_hash`` 变了 → 查不到旧审批
        → 必须重新审批。

        这防止「审批了 A，实际执行 B」。
        """
        if not action_key.strip():
            raise ValidationError(
                message="action_key 不能为空", reason=ReasonCode.VALIDATION_FAILED
            )
        if not requested_by.strip():
            raise ValidationError(
                message="requested_by 不能为空", reason=ReasonCode.VALIDATION_FAILED
            )
        if input_revision < 1:
            raise ValidationError(
                message="input_revision 必须 >= 1",
                reason=ReasonCode.VALIDATION_FAILED,
            )
        if ttl_seconds <= 0:
            raise ValidationError(
                message="ttl_seconds 必须 > 0", reason=ReasonCode.VALIDATION_FAILED
            )
        hashv = _hash32(input_payload)

        existing = (
            await session.execute(
                text(
                    f"SELECT approval_id, status, revision FROM {self.table}"
                    f" WHERE tenant_id = :t AND run_id = :rid AND action_key = :ak"
                    f"   AND input_hash = :ih LIMIT 1"
                ),
                {"t": tenant_id, "rid": run_id, "ak": action_key, "ih": hashv},
            )
        ).mappings().first()
        if existing:
            return {
                "approval_id": str(existing["approval_id"]),
                "status": str(existing["status"]),
                "revision": int(existing["revision"]),
                "created": False,
            }

        aid = _new_id("apv")
        now = datetime.now(UTC)
        await session.execute(
            text(
                f"""
                INSERT INTO {self.table} (
                    approval_id, tenant_id, workspace_id, library_id, run_id,
                    action_key, input_hash, input_revision, requested_by,
                    decided_by, status, decision_reason, expires_at, decided_at,
                    created_at, updated_at, revision, business_node_id
                ) VALUES (
                    :aid, :t, :w, :lib, :rid,
                    :ak, :ih, :irev, :rby,
                    NULL, 'pending', NULL, :exp, NULL,
                    :now, :now, 1, :node
                )
                """
            ),
            {
                "aid": aid,
                "t": tenant_id,
                "w": workspace_id,
                "lib": library_id,
                "rid": run_id,
                "ak": action_key,
                "ih": hashv,
                "irev": input_revision,
                "rby": requested_by,
                "exp": to_db_naive(now + timedelta(seconds=ttl_seconds)),
                "now": to_db_naive(now),
                "node": business_node_id,
            },
        )
        return {"approval_id": aid, "status": "pending", "revision": 1, "created": True}

    async def decide(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        approval_id: str,
        decided_by: str,
        approved: bool,
        decision_reason: str | None = None,
    ) -> None:
        """决策。

        ## 「不能自我审批」

        ``decided_by`` 与 ``requested_by`` 不同才能通过。
        这是职责分离的硬要求——自己审自己等于没有审批。

        ## 过期不能再用

        ``expires_at > now`` 才允许决策。过期后必须重新发起。
        """
        if not decided_by.strip():
            raise ValidationError(
                message="decided_by 不能为空", reason=ReasonCode.VALIDATION_FAILED
            )
        now = datetime.now(UTC)
        rev = (
            await session.execute(
                text(
                    f"SELECT revision FROM {self.table}"
                    f" WHERE tenant_id = :t AND approval_id = :aid"
                ),
                {"t": tenant_id, "aid": approval_id},
            )
        ).scalar()
        if rev is None:
            raise NotFoundError(message="审批记录不存在")

        spec = CasSpec(
            table=self.table,
            scope={"tenant_id": tenant_id, "approval_id": approval_id},
            assignments={
                "status": "approved" if approved else "rejected",
                "decided_by": decided_by,
                "decision_reason": decision_reason,
                "decided_at": to_db_naive(now),
            },
            extra_where=[
                "status = 'pending'",
                "expires_at > :__now",
                "requested_by <> :decider",
            ],
        )
        sql, params = spec.build(expected_revision=int(rev))
        params["decider"] = decided_by
        result = await session.execute(text(sql), params)
        if (result.rowcount or 0) != 1:
            row = (
                await session.execute(
                    text(
                        f"SELECT status, requested_by, expires_at FROM {self.table}"
                        f" WHERE tenant_id = :t AND approval_id = :aid"
                    ),
                    {"t": tenant_id, "aid": approval_id},
                )
            ).mappings().first()
            if row and row["requested_by"] == decided_by:
                raise ConflictError(
                    message="不能审批自己发起的请求（职责分离）",
                    reason=ReasonCode.AUTH_SELF_APPROVAL_DENIED,
                )
            if row and row["status"] != "pending":
                raise ConflictError(
                    message=f"审批已处于 {row['status']} 状态",
                    reason=ReasonCode.REVISION_CONFLICT,
                )
            raise ConflictError(
                message="审批已过期或被修改", reason=ReasonCode.REVISION_CONFLICT
            )

    async def check_approved(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        run_id: str,
        action_key: str,
        input_payload: dict,
    ) -> dict:
        """校验「这个输入」是否已被批准。

        **按 ``input_hash`` 精确匹配**——输入变了就是没批过。
        """
        hashv = _hash32(input_payload)
        row = (
            await session.execute(
                text(
                    f"SELECT approval_id, status, decided_by, decided_at, expires_at"
                    f"  FROM {self.table}"
                    f" WHERE tenant_id = :t AND run_id = :rid AND action_key = :ak"
                    f"   AND input_hash = :ih LIMIT 1"
                ),
                {"t": tenant_id, "rid": run_id, "ak": action_key, "ih": hashv},
            )
        ).mappings().first()
        if not row:
            return {
                "approved": False,
                "reason": "no_approval",
                "detail": "该输入没有对应的审批记录（可能是输入已变更）",
            }
        if row["status"] != "approved":
            return {
                "approved": False,
                "reason": "not_approved",
                "detail": f"审批状态为 {row['status']}",
            }
        if ensure_utc(row["expires_at"]) <= datetime.now(UTC):
            return {
                "approved": False,
                "reason": "expired",
                "detail": "审批已过期",
            }
        return {
            "approved": True,
            "reason": None,
            "approval_id": str(row["approval_id"]),
            "decided_by": row["decided_by"],
        }

    async def expire_stale(
        self, session: AsyncSession, *, limit: int = 100
    ) -> int:
        """把过期未决策的审批标 ``expired``。"""
        now = datetime.now(UTC)
        result = await session.execute(
            text(
                f"UPDATE {self.table} SET status = 'expired', updated_at = :now,"
                f" revision = revision + 1"
                f" WHERE status = 'pending' AND expires_at <= :now LIMIT {int(limit)}"
            ),
            {"now": to_db_naive(now)},
        )
        return result.rowcount or 0
