"""owner 执行适配器注册表（`MG-12` 的真正执行入口）。

依据：

- `03` §9.1 / §9.3：「跨模块 AdminCommandPort 仅接受 account 已认证/
  独立批准的 operation_id/command_id/参数 hash」
- `31` §18.4：``tenant.create`` = 「租户，新建ID服务端生成」，
  参数只有 ``name!`` / ``initial_workspace_name!`` / ``reason_code!``
- `25` §20.2 I5：开通事务的六件事

## 为什么要有这张表（而不是一个大 if）

`MG-12` 原先**一个执行器都没注册**，所有动作一律 503 且保持
``approved``——这是诚实但有代价的状态：平台能审批、能追溯，
却**永远开不出第一个租户**。注册表让「哪些动作真的会执行」变成
一份可点名、可测试的清单：**表里没有的键，一律 503**（不假装成功）。

## 目前只注册一个动作

| action_key | 状态 |
| --- | --- |
| ``tenant.create`` | ✅ 执行（建租户/工作空间/32 能力/0 点/素材库） |
| 其余 20 个动作 | ❌ 仍返回 503，状态保持 ``approved`` |

其余动作（``tenant.suspend``、``points.grant``、``operator.bind`` …）
在契约里各有 owner 语义，但本仓**没有**实现它们的执行体。
为「让界面好看」而写一批假成功的适配器，会让操作员以为停用/发点
已经生效——那是这套系统里最贵的错误。所以这里**只注册真做了的那个**。

## 执行顺序（为什么不是一个大事务）

1. account 侧开通（一个 UoW：租户/工作空间/32 能力/0 点/邀请）
2. asset 侧建默认素材库（**另一个 UoW**，`25` §20.2 I6
   「跨域不伪成account事务」）
3. 两步都成功后才 ``mark_executed``（**不能先写 executed 再补库**：
   那会在失败时留下「已执行」的假回执）

任一步抛错 → 操作保持 ``approved``，可重试；因为开通 ID 由名称
确定性派生，重试不会建出第二个同名租户（见 ``tenant_provisioning`` 的幂等）。
"""

from __future__ import annotations

import hmac
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from sparkrise.common.contracts.errors import (
    ConflictError,
    ForbiddenError,
    NotFoundError,
    ReasonCode,
    ValidationError,
)
from sparkrise.modules.account.application.ports.library_provisioning import (
    LibraryProvisioningPort,
)
from sparkrise.modules.account.application.tenant_provisioning import (
    TenantProvisioner,
    TenantProvisionRequest,
)

#: 已注册执行器的动作键（**这是真相**，不是注释承诺）
REGISTERED_ACTIONS: frozenset[str] = frozenset({"tenant.create", "policy.activate"})


@dataclass(frozen=True)
class ExecutionRequest:
    """执行一个已批准操作所需的全部上下文。

    **参数来自库里的 ``request_body``**，不来自本次 HTTP 请求：
    审批绑定的是当时那份意图（``request_hash``），执行必须按那份执行。
    """

    action_key: str
    body: dict[str, Any]
    engine: Any
    operator_id: str
    trace_id: str | None = None
    library_port_factory: Callable[[Any], LibraryProvisioningPort] | None = None


@dataclass(frozen=True)
class ExecutionOutcome:
    """执行结果：只回安全摘要（进 ``result_summary``）。"""

    summary: dict[str, Any]


Executor = Callable[[ExecutionRequest], Awaitable[ExecutionOutcome]]


def _library_port(request: ExecutionRequest) -> LibraryProvisioningPort | None:
    """构造素材库端口。

    **延迟 import**：``asset`` 的 UoW 只有真执行到建库时才需要，
    而 ``MG-09/10/11`` 的其它路径不该因此牵扯 asset 模块。
    """
    factory = request.library_port_factory
    if factory is not None:
        return factory(request.engine)
    if request.engine is None:
        return None
    from sparkrise.modules.account.infrastructure.adapters.asset_library_provisioner import (
        AssetLibraryProvisioner,
    )

    return AssetLibraryProvisioner(request.engine)


async def execute_tenant_create(request: ExecutionRequest) -> ExecutionOutcome:
    """执行 ``tenant.create``：一个租户 + 一个默认工作空间 + 32 能力 + 0 点 + 默认素材库。

    ## 首管理员邀请不在这条路径上

    `31:691` 原文：「首admin邀请走25受审可信交付，不假称已发邮件」。
    本动作的参数白名单**只有** ``name`` / ``initial_workspace_name`` /
    ``reason_code``——没有登录名可邀请。所以这里：

    - 不编造一个登录名；
    - 在 §notes 里明说「邀请仍需经受审可信渠道交付」；
    - 由 ``backend/scripts/provision_tenant.py --admin-login`` 或
      后续受审动作补发（`created_by_operator_id` 留痕）。
    """
    params = dict(request.body.get("parameters") or {})
    tenant_name = str(params.get("name") or "").strip()
    workspace_name = str(params.get("initial_workspace_name") or "").strip()
    reason_code = params.get("reason_code")
    if not tenant_name or not workspace_name:
        # 参数白名单已在上游校验过，这里只是不信任「库里的历史行」
        raise ValidationError(
            message="tenant.create 缺少 name 或 initial_workspace_name",
            reason=ReasonCode.VALIDATION_FAILED,
        )

    provisioner = TenantProvisioner(library_port=_library_port(request))

    # ---- 1. account 侧（一个 UoW，内部提交） ----
    from sparkrise.common.db import session_scope

    async with session_scope(request.engine) as db:
        result = await provisioner.provision_account(
            db,
            TenantProvisionRequest(
                tenant_name=tenant_name,
                workspace_name=workspace_name,
                admin_login_name=None,
                library_name=workspace_name,
                invited_by_operator_id=request.operator_id,
                reason_code=str(reason_code) if reason_code else None,
            ),
        )
        await db.commit()

    # ---- 2. asset 侧（另一 UoW） ----
    result = await provisioner.provision_library(
        result, library_name=workspace_name, engine=request.engine
    )

    summary = result.to_summary()
    summary.setdefault("notes", [])
    summary["notes"] = list(summary["notes"]) + [
        "首管理员邀请未在本动作签发：按 25 §20.2 I5 由受审可信渠道一次交付"
    ]
    return ExecutionOutcome(summary=summary)



async def execute_policy_activate(request: ExecutionRequest) -> ExecutionOutcome:
    """执行 ``policy.activate``：退旧版 + 激活指定版本（`03` §9.1 MG-12）。

    ## 三件必须做的事（少一件就是「点一下就把价格改了」）

    1. **目标只从 ``request_body.target`` 取**：审批绑定的是那份意图
       （``request_hash``），本次 HTTP 请求不能自报 policy_id。
    2. **预览内容绑定**：用与 MG-17 完全相同的纯函数重算 token 前缀并比对
       （``compute_preview_token``），确保执行的就是审批人看过的那份内容。
    3. **``blocked`` 不许放行**：`31` §18.4「未知高风险影响不可填 0 后通过」——
       重算出的影响里只要有一项 ``unknown``，这里就拒。
    """
    params = dict(request.body.get("parameters") or {})
    target = dict(request.body.get("target") or {})
    policy_id = str(target.get("resource_id") or "").strip()
    if not policy_id:
        raise ValidationError(
            message="policy.activate 的 target.resource_id 必须是被激活的版本",
            reason=ReasonCode.VALIDATION_FAILED,
        )
    try:
        expected_revision = int(str(params.get("expected_revision")))
    except (TypeError, ValueError):
        raise ValidationError(
            message="policy.activate 缺少合法的 expected_revision",
            reason=ReasonCode.VALIDATION_FAILED,
        ) from None

    from sparkrise.common.db import session_scope
    from sparkrise.modules.account.api.admin_catalog import CONFIG_CATALOG
    from sparkrise.modules.account.api.admin_configurations import (
        build_preview_vector,
        compute_preview_token,
        evaluate_preview_impacts,
        policy_cost_diff,
        preview_token_prefix,
    )
    from sparkrise.modules.account.infrastructure.persistence.billing_repositories import (
        BusinessPolicyRepository,
    )

    repo = BusinessPolicyRepository()
    async with session_scope(request.engine) as db:
        row = await repo.get_version(db, policy_id=policy_id)
        if row is None:
            raise NotFoundError(message="策略版本不存在")
        policy_key = str(row["policy_key"])
        scope_key = str(row["scope_key"])
        # 目录反查：``policy_key`` 是 ``config_key.split(".", 1)[1]``（MG-16 口径），
        # 反查时必须唯一，否则「同一 policy_key 两个 key」会让绑定校验失去意义。
        candidates = [
            spec
            for spec in CONFIG_CATALOG.values()
            if spec.object_kind == "business_policy"
            and spec.config_key.split(".", 1)[1] == policy_key
        ]
        if len(candidates) != 1:
            raise ValidationError(
                message=f"policy_key={policy_key} 在配置目录里不唯一或未注册",
                reason=ReasonCode.VALIDATION_FAILED,
            )
        spec = candidates[0]
        if scope_key != "platform":
            raise ForbiddenError(
                message="当前仅支持平台级策略激活",
                reason=ReasonCode.AUTH_SCOPE_MISSING,
            )

        active = await repo.get_active(db, policy_key=policy_key, tenant_id=None)
        impacts, blocked, blocked_reason = evaluate_preview_impacts(
            spec,
            binding_revision=None,
            expected_binding_revision=None,
            active_policy_version=int(active["version_no"]) if active else None,
            policy_cost_changes=policy_cost_diff(
                active["policy_body"] if active else None, row["policy_body"]
            ),
            inflight_consumers=None,
        )
        if blocked:
            # 未知高风险影响 = 不可放行。这不是「提示」而是闸门。
            raise ConflictError(
                message=(
                    f"预检影响未确认（{blocked_reason}），不能激活；"
                    "需先补齐该影响的可核实证据"
                ),
                reason=ReasonCode.POLICY_MISSING,
            )

        vector = build_preview_vector(
            spec=spec,
            scope_key=scope_key,
            resource_id=policy_id,
            expected_revision=str(params.get("expected_revision")),
            expected_binding_revision=None,
            document=row["policy_body"],
            impacts=impacts,
        )
        want = preview_token_prefix(compute_preview_token(vector))
        got = preview_token_prefix(params.get("preview_token"))
        if not got or not hmac.compare_digest(got, want):
            raise ConflictError(
                message="preview_token 与本次激活的目标/内容不匹配，请重新预览",
                reason=ReasonCode.REVISION_CONFLICT,
            )

        await repo.activate(db, policy_id=policy_id, expected_revision=expected_revision)
        await db.commit()

        now_active = await repo.get_version(db, policy_id=policy_id)

    return ExecutionOutcome(
        summary={
            "action": "policy.activate",
            "activated_policy_id": policy_id,
            "policy_key": policy_key,
            "scope_key": scope_key,
            "version_no": int(now_active["version_no"]) if now_active else None,
            "retired_policy_id": str(active["policy_id"]) if active else None,
            "reason_code": params.get("reason_code"),
        }
    )


#: 动作键 → 执行器。**表里没有的键一律 503**（不假装成功）
EXECUTORS: dict[str, Executor] = {
    "tenant.create": execute_tenant_create,
    "policy.activate": execute_policy_activate,
}


def has_executor(action_key: str) -> bool:
    """该动作是否有真实执行器（`MG-12` 的 503 判定依据）。"""
    return action_key in EXECUTORS


def executor_for(action_key: str) -> Executor | None:
    return EXECUTORS.get(action_key)


__all__ = [
    "EXECUTORS",
    "REGISTERED_ACTIONS",
    "ExecutionOutcome",
    "ExecutionRequest",
    "Executor",
    "execute_policy_activate",
    "execute_tenant_create",
    "executor_for",
    "has_executor",
]
