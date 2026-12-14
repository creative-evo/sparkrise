"""plan 队列的业务处理器（``plan.plan``）。

## 真做与不能做的分界

计划生成的**内容**来自 LLM（``CAP_PLAN_GENERATE``），本仓没有实现模型；
但「把生成结果推进到 ``plan_plan`` 并**落进日历**」完全是本仓的事：

| 步骤 | 做什么 | 为什么 |
| --- | --- | --- |
| 1 | ``plan_content_item``（每条一行，确定性 ID） | 用户要看到「排期 + 标题」 |
| 2 | ``plan_script_revision`` v1（脚本 + 分镜） | 详情页/生产输入要读剧本 |
| 3 | 回填 ``current_script_revision_id``（指针后置） | 循环外键，只能建完版本再指 |
| 4 | ``advance_generation``（状态推进） | 校验 ``revision`` 与 ``last_run_version`` |

payload 带 ``result``（上游/重投已生成好）→ 直接落库；不带 →
调端口；端口未注册 → :class:`PortNotConfiguredError`，**不改任何状态**。

## 第 4 步为什么必须**在内容之后**（事务边界，UE-port-22 缺口 3）

两种失败方向都想过：

| 顺序 | 若中途失败 | 用户看到 |
| --- | --- | --- |
| 先状态、后内容 | 状态已提交为 ``ready``，内容写入失败 | 「生成成功，日历空」——**假成功**，用户无法自救 |
| **先内容、后状态**（本实现） | 内容回滚、状态仍 ``generating`` | 「还在生成」，重投一次就好 |

处理器**不自己 commit**（``runtime/tasks.py`` 成功才提交），所以
「内容 + 状态」在同一个事务里：要么一起进，要么一起退。
宁可让状态没推进、用户重跑，也不要状态显示成功却一条内容都没有。

## 幂等（重复投递不重复建）

三层，从外到内：

1. **状态终态短路**：``plan.status ∈ {ready, confirmed, failed}`` 直接返回
   ``unchanged``（重复投递走这条）
2. **确定性 ``content_id``**：``sha256(tenant|plan_id|序号)[:24]``。同一
   ``(plan, 序号)`` 永远是同一行——即使上一轮提交了一半，重跑也只会
   **跳过已存在的条目**
3. **先查后插**：命中已有行就跳过（连 ``plan_script_revision`` 也不再建），
   因为 ``script_revision.version_no`` 是 ``max+1``，重复调用会产出 v2、v3

为什么不用「随机 ID + 唯一键冲突回滚」：一次冲突会让整个事务失败，
连带**其它本来该建的条目**也进不去；先查后插是逐条幂等。

## ``items`` 为空时的行为（保持向后兼容）

模型/上游没给内容项 → **照旧只推进状态**，但记一条 ``warning``：
「生成未返回内容项」。理由：不能因为一次模型抽风就把状态机卡在
``generating``（重试不会变好，只会拖住整个计划）；代价是可能出现
「ready 但日历为空」，所以必须留下可 grep 的告警让运维看见。
"""

from __future__ import annotations

import hashlib
from datetime import date
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from sparkrise.common.contracts.errors import (
    ConflictError,
    NotFoundError,
    ReasonCode,
    ValidationError,
)
from sparkrise.common.external_ports import (
    CAP_PLAN_GENERATE,
    PortNotConfiguredError,
    await_result,
    get_port,
)
from sparkrise.common.observability.logging import get_logger, log_extra
from sparkrise.modules.plan.infrastructure.persistence.repositories import (
    PLAN_CONTENT_TYPES,
    ContentItemRepository,
    PlanRepository,
    ScriptRevisionRepository,
)

log = get_logger("plan.tasks")

TASK_NAME_PLAN = "sr.plan.plan.batch"

#: 生成阶段的终态（重复投递直接返回）
_GENERATION_DONE = frozenset({"ready", "confirmed", "failed"})

#: 允许由生成结果写入的状态
_RESULT_STATUS = frozenset({"ready", "failed"})

#: 剧本版本初始状态（等用户确认后由 ``confirm_script`` 置 ``confirmed``）。
#: 内容项本身由 ``ContentItemRepository.create`` 置 ``draft``——
#: 生成不等于用户确认（`03` PL-09），所以**不代用户写** ``confirmed_*``。
_SCRIPT_VERSION_STATUS = "draft"


class PlanItem(BaseModel):
    """一条生成出来的日历内容项（含脚本与分镜）。

    **严格校验**（``extra="forbid"``）：模型很爱多给几个自造字段，
    静默吞掉意味着我们永远发现不了 prompt 跑偏。缺日期/空脚本直接拒——
    写进库里就是一条点不开的空条目。
    """

    model_config = ConfigDict(extra="forbid")

    #: 排期（``YYYY-MM-DD``；Pydantic 会拒绝非法日期与带时刻的串）
    schedule_date: date
    #: 内容类型白名单（见 ``PLAN_CONTENT_TYPES``）
    content_type: str = "other"
    #: 标题（落 ``plan_content_item.title``，255 上限）
    title: str = Field(min_length=1, max_length=255)
    #: 脚本文本（``plan_script_revision.script``，LONGTEXT）
    script: str = Field(min_length=1)
    #: 结构化分镜（``plan_script_revision.storyboard``，JSON 数组）
    storyboard: list[dict[str, Any]] = Field(default_factory=list)

    @field_validator("title", "script")
    @classmethod
    def _not_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("不能是空白串")
        return value

    @field_validator("content_type")
    @classmethod
    def _known_content_type(cls, value: str) -> str:
        if value not in PLAN_CONTENT_TYPES:
            raise ValueError(
                f"非法 content_type {value!r}；允许 {sorted(PLAN_CONTENT_TYPES)}"
            )
        return value

    @field_validator("storyboard")
    @classmethod
    def _storyboard_is_list_of_objects(
        cls, value: list[dict[str, Any]]
    ) -> list[dict[str, Any]]:
        for index, shot in enumerate(value):
            if not isinstance(shot, dict):
                raise ValueError(f"storyboard[{index}] 必须是对象")
        return value


class PlanResult(BaseModel):
    """生成结果：状态 + 错误码 + **内容项**。

    ``items`` 缺失/为空 = 上游只给了状态（旧行为）：只推进状态，不建内容。
    ``status != "ready"`` 时**不允许**带内容项——那会把「失败却写了半份日历」
    这种自相矛盾的状态落进库。
    """

    model_config = ConfigDict(extra="forbid")

    status: str = "ready"
    error_code: str | None = None
    items: list[PlanItem] | None = None

    @model_validator(mode="after")
    def _items_only_when_ready(self) -> PlanResult:
        if self.items and self.status != "ready":
            raise ValueError(f"状态 {self.status} 不能携带内容项")
        return self


class PlanPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    plan_id: str
    result: PlanResult | None = None


def content_item_id_for(tenant_id: str, plan_id: str, index: int) -> str:
    """确定性 ``content_id``：同一 ``(tenant, plan, 序号)`` 永远同一行。

    不透明、不超过 150 字符、跨进程稳定（纯函数），
    所以 worker 重试不会插出第二条。
    """
    digest = hashlib.sha256(f"{tenant_id}|{plan_id}|{index}".encode()).hexdigest()
    return f"cnt_{digest[:24]}"


async def _persist_items(
    session: Any,
    *,
    tenant_id: str,
    plan: dict[str, Any],
    plan_id: str,
    items: list[PlanItem],
) -> dict[str, Any]:
    """逐条落 ``plan_content_item`` + ``plan_script_revision`` + 回填指针。

    **不 commit**：与状态推进同属一个事务（见模块 docstring 的事务边界）。
    已存在的条目（确定性 ID 命中）跳过，连版本也不建——否则
    ``version_no = max+1`` 会让重跑产出 v2。
    """
    for field in ("workspace_id", "library_id", "business_node_id"):
        if not plan.get(field):
            raise ValidationError(
                message=f"计划行缺 {field}，无法创建内容项",
                reason=ReasonCode.VALIDATION_FAILED,
            )

    workspace_id = str(plan["workspace_id"])
    library_id = str(plan["library_id"])
    business_node_id = str(plan["business_node_id"])

    contents = ContentItemRepository()
    scripts = ScriptRevisionRepository()

    created: list[dict[str, str]] = []
    skipped: list[str] = []

    for index, item in enumerate(items):
        content_id = content_item_id_for(tenant_id, plan_id, index)
        if await contents.get(session, tenant_id=tenant_id, content_id=content_id):
            skipped.append(content_id)
            continue

        # 顺序固定：content_item（指针 NULL）→ script_revision → 回填指针。
        # 循环外键（rel219）决定这个次序，反过来插会 1452。
        await contents.create(
            session,
            tenant_id=tenant_id,
            workspace_id=workspace_id,
            library_id=library_id,
            business_node_id=business_node_id,
            plan_id=plan_id,
            schedule_date=item.schedule_date,
            content_type=item.content_type,
            title=item.title,
            content_id=content_id,
        )
        revision = await scripts.create(
            session,
            tenant_id=tenant_id,
            workspace_id=workspace_id,
            library_id=library_id,
            business_node_id=business_node_id,
            content_id=content_id,
            title=item.title,
            script=item.script,
            storyboard=item.storyboard,
            input_payload={"plan_id": plan_id, "index": index},
            source_service="plan",
            status=_SCRIPT_VERSION_STATUS,
        )
        await contents.set_current_script(
            session,
            tenant_id=tenant_id,
            content_id=content_id,
            script_revision_id=str(revision["script_revision_id"]),
            expected_revision=1,  # 刚建的 content_item 必然是 revision=1
        )
        created.append(
            {
                "content_id": content_id,
                "script_revision_id": str(revision["script_revision_id"]),
            }
        )

    return {"created": created, "skipped": skipped}


async def handle_plan(session: Any, envelope: Any) -> dict[str, Any]:
    """推进一次计划生成（内容项 + 状态，一次事务）。"""
    tenant_id = envelope.scope.tenant_id
    payload = PlanPayload.model_validate(envelope.payload)

    repo = PlanRepository()
    plan = await repo.get(session, tenant_id=tenant_id, plan_id=payload.plan_id)
    if plan is None:
        raise NotFoundError(message="计划不存在")
    if str(plan["status"]) in _GENERATION_DONE:
        return {"plan_id": payload.plan_id, "status": str(plan["status"]), "unchanged": True}
    if str(plan["status"]) not in {"draft", "generating"}:
        raise ConflictError(message=f"计划状态 {plan['status']} 不允许推进生成")

    result = payload.result
    if result is None:
        port = get_port(CAP_PLAN_GENERATE)
        if port is None:
            raise PortNotConfiguredError(CAP_PLAN_GENERATE, task_name=TASK_NAME_PLAN)
        generated = await await_result(
            port(
                plan_id=payload.plan_id,
                tenant_id=tenant_id,
                input_snapshot=plan.get("input_snapshot"),
                payload=envelope.payload,
            )
        )
        result = PlanResult.model_validate(generated)

    if result.status not in _RESULT_STATUS:
        raise ValidationError(
            message=f"生成结果状态只能是 {sorted(_RESULT_STATUS)}",
            reason=ReasonCode.VALIDATION_FAILED,
        )

    items = list(result.items or ())
    out: dict[str, Any] = {"plan_id": payload.plan_id, "status": result.status}

    if items:
        persisted = await _persist_items(
            session,
            tenant_id=tenant_id,
            plan=plan,
            plan_id=payload.plan_id,
            items=items,
        )
        out["content_items"] = len(persisted["created"])
        out["skipped_existing"] = len(persisted["skipped"])
        log.info(
            "计划内容项落库",
            extra=log_extra(
                event_name="plan.content_items.persisted",
                operation_id=payload.plan_id,
                safe_reason=(
                    f"created={len(persisted['created'])}"
                    f",skipped={len(persisted['skipped'])}"
                ),
            ),
        )
    else:
        # 不卡状态机，但必须留痕：ready 且日历为空是"可 grep 的异常"。
        # ``failed`` 本来就没有内容，不算异常，所以只在 ready 时告警。
        if result.status == "ready":
            log.warning(
                "生成未返回内容项：只推进状态（日历仍为空）",
                extra=log_extra(
                    event_name="plan.generation.no_items",
                    operation_id=payload.plan_id,
                ),
            )

    # **最后**推进状态：内容写不进去时状态绝不能先变成 ready
    await repo.advance_generation(
        session,
        tenant_id=tenant_id,
        plan_id=payload.plan_id,
        expected_revision=int(plan["revision"]),
        expected_run_version=int(plan["last_run_version"]),
        status=result.status,
        error_code=result.error_code,
    )

    log.info(
        "计划生成推进",
        extra=log_extra(event_name="plan.generation.advanced", operation_id=payload.plan_id),
    )
    return out


__all__ = [
    "TASK_NAME_PLAN",
    "PlanItem",
    "PlanPayload",
    "PlanResult",
    "content_item_id_for",
    "handle_plan",
]
