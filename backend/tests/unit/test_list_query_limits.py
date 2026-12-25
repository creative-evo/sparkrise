"""`UE-env-02`：列表分页参数必须与合同一致——**但「一致」要逐条查，不能一刀切**。

## 这条测试为什么存在

`31` §1 的通用 ListQuery 是「默认 50，1～200」（WL-173 由 20/100 调整）。调这个口径
时是**逐个人工改**的，于是偏了一大半：本次扫描发现客户域 11 处偏离
（`20/100` × 3、`100/500` × 1、`100/200` × 3、`500/1000` × 1、`200/500` × 1，
外加 `chunk_limit` 的 `100/500`）。

**逐个人工改，就必然有人漏**——所以判据不能是「我改过了」，必须是一条扫全表的护栏。

## 但第一版护栏写错了，这是更要紧的教训

第一版假设「所有 limit 都该是 50/200」，于是管理端 8 个端点全红。**红得对，
结论错**：合同对管理端有专门的、**更严的**口径——

| 接口 | 合同明文 | 出处 |
| --- | --- | --- |
| MG-07 审计事件 | `AuditListQueryV1`：cursor/limit（**20/100**） | `31:677` |
| MG-13 运行摘要 | limit **20 默认/最大 100** | `31:611` |
| 操作列表 | `AdminOperationListQueryV1`：limit（**默认20/最多100**） | `31:659` |
| AI-05 分块 | `chunk_limit` **20/100** | `31:527` |

**如果按「统一 50/200」改下去，就是把一个合规的实现改成超上限的实现**——
一次「统一」把 8 处正确改成错误，而测试会因为「统一了」而变绿。
护栏的价值不在于「都能过」，而在于**每次放行都指得出依据**。

## 判据：从 FastAPI 运行时对象读

读源码文本会漏掉动态生成的参数，也测不出「默认值有没有真的生效」。这里直接取
`route.dependant` 里 FastAPI 执行时看到的那一份 `Query`，连同它
`metadata` 里的 `Ge`/`Le` 对象。

> 注意 Pydantic 2 把 `ge`/`le` 收进 `field_info.metadata`，**`field_info` 上
> 没有 `.ge` 属性**。第一版直接读 `field.ge` 报错，改成读 metadata 才修好。
"""

from __future__ import annotations

from typing import Any

import pytest
from fastapi.routing import APIRoute

from sparkrise.app.main import app as _app

#: 通用 ListQuery（`31` §1，WL-173 定案）
LISTQUERY = (50, 1, 200)

#: 管理端受审列表（`31:611` / `31:659` / `31:677`）
ADMIN_STRICT = (20, 1, 100)

#: 逐端点口径。**这张表本身就是「依据在哪」的记录**。
LIMITS: dict[tuple[str, str], tuple[int, int, int]] = {
    # --- 通用 ListQuery（客户域，31 §1）：默认 50，1～200 ---
    ("sparkrise.modules.asset.api.routes.assets", "list_assets"): LISTQUERY,
    ("sparkrise.modules.asset.api.routes.assets", "list_recycle_bin"): LISTQUERY,
    ("sparkrise.modules.asset.api.routes.assets", "list_asset_versions"): LISTQUERY,
    ("sparkrise.modules.asset.api.routes.brands", "list_brands"): LISTQUERY,
    ("sparkrise.modules.asset.api.routes.libraries", "list_libraries"): LISTQUERY,
    ("sparkrise.modules.asset.api.routes.knowledge", "list_knowledge"): LISTQUERY,
    ("sparkrise.modules.asset.api.routes.avatars", "list_avatars"): LISTQUERY,
    ("sparkrise.modules.asset.api.routes.models", "list_model_access_policies"): LISTQUERY,
    ("sparkrise.modules.asset.api.routes.models", "list_custom_fields"): LISTQUERY,
    ("sparkrise.modules.asset.api.routes.artifacts", "list_artifacts"): LISTQUERY,
    ("sparkrise.modules.asset.api.routes.hierarchy", "list_hierarchy_schemas"): LISTQUERY,
    ("sparkrise.modules.asset.api.routes.hierarchy", "list_business_nodes"): LISTQUERY,
    ("sparkrise.modules.asset.api.routes.categories", "list_categories"): LISTQUERY,
    ("sparkrise.modules.viral.api.routes.viral", "list_viral_items"): LISTQUERY,
    ("sparkrise.modules.viral.api.routes.viral", "list_viral_versions"): LISTQUERY,
    ("sparkrise.modules.conversation.api.routes.conversation", "list_conversations"): LISTQUERY,
    ("sparkrise.modules.conversation.api.routes.conversation", "list_messages"): LISTQUERY,
    ("sparkrise.modules.plan.api.routes.contents", "list_content_items"): LISTQUERY,
    ("sparkrise.modules.plan.api.routes.plans", "list_plans"): LISTQUERY,
    ("sparkrise.modules.production.api.routes.tasks", "list_generation_tasks"): LISTQUERY,
    ("sparkrise.modules.production.api.routes.edits", "list_edit_versions"): LISTQUERY,
    ("sparkrise.modules.distribution.api.routes.platforms", "list_platform_accounts"): LISTQUERY,
    ("sparkrise.modules.distribution.api.routes.publishing", "list_publish_tasks"): LISTQUERY,
    ("sparkrise.modules.insight.api.routes.metrics", "list_import_row_errors"): LISTQUERY,
    ("sparkrise.modules.insight.api.routes.metrics", "list_metric_observations"): LISTQUERY,
    ("sparkrise.modules.account.api.routes.billing", "list_billing_records"): LISTQUERY,
    # `AC-11` GET /points-accounts：`31:67` Page<PointsSummary> + `31` §1 通用 ListQuery；
    # 无分页参数的旧裸数组兼容分支见 `test_ac11_pagination.py`（R5-3）。
    ("sparkrise.modules.account.api.routes.billing", "list_points_accounts"): LISTQUERY,
    ("sparkrise.modules.account.api.routes.billing", "list_business_policies"): LISTQUERY,
    ("sparkrise.modules.plan.api.routes.contents", "list_script_revisions"): LISTQUERY,
    ("sparkrise.modules.account.api.routes.billing", "list_notifications"): LISTQUERY,
    ("sparkrise.modules.account.api.routes.session_context", "list_my_tenants"): LISTQUERY,
    # `AC-07` / `AC-09` / `AC-16` 的集合 GET：`03` §2 未给专门档位，
    # 按 `31` §1 通用 ListQuery（50，1～200）。
    ("sparkrise.modules.account.api.routes.workspaces", "list_workspaces"): LISTQUERY,
    ("sparkrise.modules.account.api.routes.memberships", "list_memberships"): LISTQUERY,
    (
        "sparkrise.modules.account.api.routes.invitations",
        "list_membership_invitations",
    ): LISTQUERY,
    # --- 客户域但**不走** 31 §1（有专门明文） ---
    # `AC-19` 客户侧充值订单：`31:742` 明写「GET列表默认20/最大100」。
    # 财务单据列表单页过大会让按订单核对的人失去页码感。
    ("sparkrise.modules.account.api.routes.billing", "list_recharge_orders"): (20, 1, 100),
    # --- 管理端受审列表（更严，20/100） ---
    # `MG-19` 管理端充值订单，与客户侧 `AC-19` 同名不同模块（这正是必须带模块名的原因）
    ("sparkrise.modules.account.api.admin_routes", "list_recharge_orders"): ADMIN_STRICT,
    ("sparkrise.modules.account.api.admin_routes", "list_operators"): ADMIN_STRICT,
    ("sparkrise.modules.account.api.admin_routes", "list_tenants"): ADMIN_STRICT,
    ("sparkrise.modules.account.api.admin_routes", "list_policy_versions"): ADMIN_STRICT,
    ("sparkrise.modules.account.api.admin_routes", "list_points_ledger"): ADMIN_STRICT,
    ("sparkrise.modules.account.api.admin_routes", "list_cash_ledger"): ADMIN_STRICT,
    # `31:677` AuditListQueryV1：cursor/limit（20/100）
    ("sparkrise.modules.account.api.admin_routes", "list_audit_events"): ADMIN_STRICT,
    # `31:659` AdminOperationListQueryV1：limit（默认20/最多100）
    ("sparkrise.modules.account.api.admin_operations", "list_operations"): ADMIN_STRICT,
}

#: 合同里**没找到明文 limit 口径**的端点——不约束，但必须点名，
#: 不能靠「不在表里就跳过」悄悄放过。
UNCONSTRAINED: frozenset[tuple[str, str]] = frozenset(
    {
        # MG-19 `GET /points-accounts/{id}`（`31:193`）：只说「返回账户行 revision」，
        # 没给 limit 口径；实现带 limit=20/100 属自定义上限，无合同可核。
        ("sparkrise.modules.account.api.admin_routes", "get_points_account"),
        # MG-14/15/16 配置目录、版本、变更列表（`31:188` 等）：只说「ListQuery」，
        # 未注明管理端档位；`31:659` 的 AdminOperationListQueryV1 只覆盖操作列表。
        # **属合同缺口**，不在代码侧单方面裁决——先记进台账，由合同 owner 定。
        ("sparkrise.modules.account.api.admin_configurations", "list_configuration_catalog"),
        ("sparkrise.modules.account.api.admin_configurations", "get_configuration"),
        ("sparkrise.modules.account.api.admin_configurations", "list_configuration_changes"),
    }
)

#: 参数名不是通用 `limit` 的例外（按 `31:527` 单独规定 20/100）。
EXTRA_PARAM_LIMITS: dict[tuple[str, str], tuple[int, int, int]] = {
    ("get_asset_parse_detail", "chunk_limit"): (20, 1, 100),
}


def _bounds_of(field: Any) -> tuple[int | None, int | None]:
    """从 Pydantic 的 ``metadata`` 里取真实上下界。

    ``Query(ge=1, le=200)`` 在 Pydantic 2 里把 ``ge``/``le`` 收进
    ``field_info.metadata`` 的 ``Ge``/``Le`` 对象，**``field_info`` 上没有
    ``.ge`` 属性**——第一版直接读 `field.ge` 就是这样炸的。
    `gt`/`lt` 换算成等价闭区间，避免「写成 gt=0, lt=201」绕过断言。
    """
    lo = hi = None
    for item in list(getattr(field, "metadata", []) or []):
        if getattr(item, "ge", None) is not None:
            lo = item.ge
        if getattr(item, "gt", None) is not None:
            lo = item.gt + 1
        if getattr(item, "le", None) is not None:
            hi = item.le
        if getattr(item, "lt", None) is not None:
            hi = item.lt - 1
    return lo, hi


def _iter_limit_params() -> list[tuple[str, str, str, Any]]:
    """枚举全部路由上名字以 ``limit`` 结尾的查询参数。

    返回 ``(模块名, 函数名, 参数名, field_info)``。**必须带模块名**：
    `list_recharge_orders` 在客户域（`account/routes/billing.py`，`AC-19`）
    与管理端（`account/api/admin_routes.py`，`MG-19`）**同名但口径不同**
    （20/100 vs 20/100——数值相同但依据不同，将来任一方改动不能互相带偏）。
    只按函数名索引会让先注册的那个覆盖另一个。
    """
    out: list[tuple[str, str, str, Any]] = []
    for route in _app.routes:
        if not isinstance(route, APIRoute):
            continue
        module = getattr(route.endpoint, "__module__", "")
        for param in route.dependant.query_params:
            if not param.name.endswith("limit"):
                continue
            out.append((module, route.endpoint.__name__, param.name, param.field_info))
    return out


def test_scan_actually_finds_limit_params() -> None:
    """先证明扫描有效——扫不到东西的测试永远绿，等于没有。"""
    found = _iter_limit_params()
    assert len(found) >= 25, (
        f"只扫到 {len(found)} 个 limit 参数，扫描逻辑可能已失效"
        "（`main.app` 结构变化会导致 route.dependant 读不到）"
    )
    names = {name for _, _, name, _ in found}
    assert "limit" in names
    assert "chunk_limit" in names, "AI-05 的 chunk_limit 应当被扫到"


@pytest.mark.parametrize(
    ("module_name", "route_name", "param_name", "field"),
    [pytest.param(*c, id=f"{c[1]}.{c[2]}") for c in _iter_limit_params()],
)
def test_limit_matches_contract(
    module_name: str, route_name: str, param_name: str, field: Any
) -> None:
    """每个 `*limit` 的默认值与上下界都必须落在**它自己那一档**口径上。"""
    spec = EXTRA_PARAM_LIMITS.get((route_name, param_name))
    if spec is None:
        spec = LIMITS.get((module_name, route_name))
    if spec is None:
        assert (module_name, route_name) in UNCONSTRAINED, (
            f"{module_name}.{route_name}.{param_name} 既不在 LIMITS 也不在 UNCONSTRAINED。"
            "新增列表接口时必须先查合同口径；查不到就显式登记进 UNCONSTRAINED，"
            "并写清为什么查不到——不能靠「不在表里就跳过」悄悄放过"
        )
        return

    want_default, want_min, want_max = spec
    lo, hi = _bounds_of(field)
    assert field.default == want_default, (
        f"{route_name}.{param_name} 默认值 {field.default} ≠ {want_default}"
    )
    assert lo == want_min, f"{route_name}.{param_name} 下界 {lo} ≠ {want_min}"
    assert hi == want_max, (
        f"{route_name}.{param_name} 上界 {hi} ≠ {want_max}；"
        "超上限会被响应字节硬界 1MiB 撞翻，先崩在序列化而不是给用户明确 422"
    )


def test_admin_endpoints_use_the_stricter_budget() -> None:
    """管理端受审列表用更严的 20/100，**不能「统一」成客户的 50/200**。

    这条是给未来的自己看的：`31 §1` 说「列表通用 ListQuery 默认50」，很容易
    理解成「全部列表都该 50/200」。但 `31:611`/`31:659`/`31:677` 对管理端给了
    **更小的**上限（20/100）。

    把它改成 50/200 会让测试变绿（统一了嘛），**但那是把合规改成超上限**。
    """
    admin_names = {n for n, s in LIMITS.items() if s == ADMIN_STRICT}
    assert len(admin_names) >= 8, "管理端受审列表应有 8 个以上"
    assert "list_assets" not in admin_names
    assert "list_conversations" not in admin_names


def test_unconstrained_list_is_short_and_explained() -> None:
    """未约束清单不能膨胀——每进一个都要有「为什么查不到口径」的理由。"""
    assert len(UNCONSTRAINED) <= 4, (
        f"UNCONSTRAINED 已 {len(UNCONSTRAINED)} 项；每加一项都应在注释里写清"
        "「合同哪一句没给口径」，否则它只是把偏离藏起来的地方"
    )
