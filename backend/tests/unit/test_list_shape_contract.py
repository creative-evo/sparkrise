"""护栏：**任何 GET 端点都不许再返回裸 ``list[...]``**（`UE-env-01`）。

## 为什么要有这条

`31:272` 原文：「所有标为 ListQuery 的集合 GET 返回 ``Page<该View>``，
详情返回单对象」。但实现里有三个接口（`AC-19` / `PL-01` / `PL-09`）代码
返回裸 ``list[...]``——前端只能拿到第一页，多出来的数据**静默消失**，没有
任何信号能察觉。

逐个手工改是改得完的，但**下一个人加列表接口时还会再犯**。所以判据不能是
「我改过了」，必须是一条能扫全部路由的护栏。

## ⚠️ ``31:272`` 的 ``31`` 是**文档编号**，不是行号前缀

指 `deliverables/31-接口DTO与内部事件实施合同.md`（838 行），**不是**
`03-技术方案.md`（473 行）。本文件曾把这个出处弄错过一次：去
`03-技术方案.md` 里 grep `ListQuery` 得到空结果，就误判「合同里没有这句话」
并改写了依据——**那个「纠正」本身才是错的**。核对 `XX:NNN` 之前先确认 `XX`
对应哪份文档，别拿行号去猜文件名。

## 为什么不读源码文本

源码里 ``response_model=list[X]`` 与 ``Page`` 别名、字符串注解、运行时拼装
都会让文本匹配失真。这里读 FastAPI 装配后的 ``route.response_model``——
它才是执行时真正生效的那个模型。

## ⚠️ 泛型 ``Page[XxxView]`` 的 ``get_origin`` 是 ``Page``，不是 ``list``

上一版扫描脚本用 ``rm.__name__`` 判 ``list``，把 ``Page<BrandView>`` 误报成裸数组。
这里判的是 ``typing.get_origin(rm) is list``：只有**裸** ``list[X]`` 才命中，
``Page[X]`` 的 origin 是 ``Page`` 类，天然不会被误伤。

## 白名单的规则

每一条都必须写清依据（合同行号 / 为什么不是集合）。**白名单不是「懒得改」的
垃圾桶**：合同明确要求 ``Page`` 却还没迁移的端点，登记在
``KNOWN_UNMIGRATED`` 里并注明台账条目，它们不进 ``EXEMPT``。
"""

from __future__ import annotations

import typing

import pytest
from fastapi.routing import APIRoute

from sparkrise.app.main import app as _app

#: 合同**确实不是** ``Page`` 的裸数组端点：``(模块, 函数) -> 依据``。
EXEMPT: dict[tuple[str, str], str] = {
    # 已迁移（R5-3 / C4）：`list_points_accounts`（`31:67` ``Page<PointsSummary>``）
    # 的 ``response_model`` 已是 ``Page[PointsAccountView]``，原豁免条目已删除。
    # 兼容期旧客户端（**未带** ``limit`` 且**未带** ``cursor``）仍拿到裸数组，
    # 但那是路由内显式 ``JSONResponse`` 绕过 ``response_model`` 的分支，
    # 不改变本扫描看到的模型；兼容窗口与「仅无分页参数触发」的断言见
    # `test_ac11_pagination.py` 与下方 ``test_points_accounts_*``。
    # `31:102`/`31:403` 的 `AS-21 GET /model-options` 响应是**固定对象**
    # `ModelOptions{stage,items,default_model_version_id,revision}`，
    # 不是集合包裹——`items` 是其中一段，外面不能再套 Page。
    ("sparkrise.modules.asset.api.routes.models", "list_model_options"):
        "31:102/403：固定对象 ModelOptions，不是集合",
}

#: 合同明文是 ``Page`` 但**尚未迁移**的端点：``(模块, 函数) -> 依据（合同行号 + 派单方）``。
#:
#: ## 为什么不塞进 ``EXEMPT``
#:
#: 「未迁移」和「不需要迁移」是两件事。混进白名单就是把欠债洗成合规——
#: `UE-env-02` 已经在这个思路上栽过一次（当时把 8 处**更严的**管理端口径
#: 「统一」成通用口径，测试全绿、实现变超上限）。所以这里单列一张表，
#: 它每次出现都在提醒：**这些是债，不是设计**。
#:
#: ## (a) 每条的合同依据（逐行核过 `31` 原文，全是 ``Page<...> / 200``）
#:
#: - `list_billing_records`——`31:68` ``Page<BillingSummary>``（AC-13，account 客户流）
#: - `list_business_policies`——`31:71` ``Page<PolicyPublicSummary>``（AC-15，account 客户流）
#: - `list_script_revisions`——`31:121` ``Page<ScriptRevisionView>``（PL-04，plan）
#:
#: asset 侧的 `list_categories`（`31:80`）与 `list_artifacts`（`31:109`）
#: 已迁移为 ``Page``，从本表删除——**这个表只减不增**。
#:
#: 不在本轮一次做完，是因为剩下的各有 owner 的历史上下文（account 客户流）。
#: 台账登记 + 按模块派单，不在这里顺手改。
#:
#: ## (b) 上限 5，且**只许减不许增**
#:
#: 5 是「迁移前已知债务的真实数量」，不是预算额度。迁移一条就删一条，
#: 数量随迁移下降。**任何人都不许为了让自己过关而往这里加新条目**——
#: 新增列表接口的正确做法是当场做完分页。
#:
#: ## (c) 「新债进不来」是怎么保证的（两层，都不靠自觉）
#:
#: 第一层：`test_no_bare_list_get_response` 是**参数化到每条扫出来的裸数组路由**上的。
#: 有人新加一个裸 ``list[...]`` 的 GET，参数化会多出一个用例，而它既不在
#: ``EXEMPT`` 也不在本表里 → 当场红。（已实测：临时往 ``app.routes`` 塞一个
#: ``response_model=list[str]`` 的 GET，扫描器立即扫到并抛断言。）
#:
#: 第二层：就算有人把它登记进本表，`test_known_unmigrated_does_not_grow`
#: 也会红（6 > 上限 5，已实测）。**而且「换一条」的绕法也不通**：被删掉的那条
#: 仍然裸着，它自己的参数化用例会立刻红——凑不出「数量不变但账变新」的状态。
#:
#: 唯一不拦的情况：**别人迁移完但忘了删这里的条目**。参数化用例会随路由消失
#: 而自然不再生成，表里残留一条也不会红（数量只会虚高，不会掩盖新债）。
#: 刻意不自动清理：那会让迁移方必须同时改本文件，与「同一文件两拨人改」的
#: 撞车风险相比，残留一行注释的代价更小。
#:
#: ## 现状：**已清空**
#:
#: 原有 5 条已全部迁移完（`AC-13`/`AC-15`/`PL-04` 于 account/plan 侧，
#: `AS-06`/`AS-25` 于 asset 侧）。表空着不是「不用管」，而是**新债一律不许进**
#: ——`KNOWN_UNMIGRATED_MAX = 0` 让「塞一条进去」当场红。
KNOWN_UNMIGRATED: dict[tuple[str, str], str] = {}

#: ``KNOWN_UNMIGRATED`` 的容量上限：**当前债务的真实数量**，只能随迁移减少，
#: 不能随「新欠账」增加（理由见上表 (b)/(c) 两段）。
#:
#: 现在是 **0**：5 条全迁完。从 5 降到 0 是「随迁移递减」的正常方向；
#: 将来若真出现必须暂缓的契约债，要先在台账立条再调高这里——
#: **不调高就塞不进来**，这正是护栏要的效果。
KNOWN_UNMIGRATED_MAX = 0


def _get_bare_list_routes() -> list[tuple[str, str, str]]:
    """枚举 ``response_model`` 为裸 ``list[...]`` 的 GET 端点。"""
    out: list[tuple[str, str, str]] = []
    for route in _app.routes:
        if not isinstance(route, APIRoute):
            continue
        if "GET" not in (route.methods or set()):
            continue
        rm = route.response_model
        if rm is None:
            continue
        if typing.get_origin(rm) is list:
            out.append(
                (
                    getattr(route.endpoint, "__module__", ""),
                    route.endpoint.__name__,
                    route.path,
                )
            )
    return out


def test_scan_actually_finds_routes() -> None:
    """先证明扫描有效——扫不到东西的测试永远绿，等于没有。"""
    total = [
        r for r in _app.routes
        if isinstance(r, APIRoute) and "GET" in (r.methods or set())
    ]
    assert len(total) >= 80, f"只扫到 {len(total)} 个 GET 路由，扫描逻辑可能已失效"
    # 已知一定是 `Page` 的端点不能被误判成裸数组（泛型 origin 的坑）
    bare = {(m, n) for m, n, _ in _get_bare_list_routes()}
    assert (
        "sparkrise.modules.asset.api.routes.assets", "list_assets"
    ) not in bare, "把 Page<AssetView> 判成裸 list 了——判据写错"


@pytest.mark.parametrize(
    ("module_name", "route_name", "path"),
    _get_bare_list_routes(),
    ids=lambda v: v if isinstance(v, str) else str(v),
)
def test_no_bare_list_get_response(
    module_name: str, route_name: str, path: str
) -> None:
    """裸 ``list[...]`` 必须是白名单里的显式例外，且写得出依据。"""
    key = (module_name, route_name)
    if key in EXEMPT:
        assert EXEMPT[key].strip(), f"{key} 在 EXEMPT 里但没有写依据"
        return
    if key in KNOWN_UNMIGRATED:
        assert KNOWN_UNMIGRATED[key].strip(), f"{key} 在 KNOWN_UNMIGRATED 里但没有写依据"
        return
    raise AssertionError(
        f"{module_name}.{route_name}（GET {path}）返回裸 list。\n"
        "合同 31:272 要求集合 GET 返回 Page{items,next_cursor}。\n"
        "改成分页；若合同确实不是 Page，登记进 EXEMPT 并写清合同行号。"
    )


def test_exempt_entries_carry_contract_basis() -> None:
    """EXEMPT 每条都必须是「查过合同」的结论，不能是空话。"""
    assert EXEMPT, "白名单为空时本测试无意义"
    for key, basis in EXEMPT.items():
        assert any(ch.isdigit() for ch in basis), (
            f"{key} 的依据里没有合同行号：{basis!r}"
        )


def test_known_unmigrated_does_not_grow() -> None:
    """已知欠账只许还、不许添——超了就是又有人把新接口写成裸数组。"""
    assert len(KNOWN_UNMIGRATED) <= KNOWN_UNMIGRATED_MAX, (
        f"KNOWN_UNMIGRATED 已 {len(KNOWN_UNMIGRATED)} 项（上限 {KNOWN_UNMIGRATED_MAX}）。"
        "新增列表接口请直接做分页，不要登记成欠账"
    )


def test_fixed_endpoints_are_gone_from_bare_list() -> None:
    """本轮改过的三条**必须**真的不在裸数组里了（防有人改回去）。"""
    fixed = {
        ("sparkrise.modules.account.api.routes.billing", "list_recharge_orders"),
        ("sparkrise.modules.plan.api.routes.plans", "list_plans"),
        ("sparkrise.modules.plan.api.routes.contents", "list_content_items"),
    }
    bare = {(m, n) for m, n, _ in _get_bare_list_routes()}
    assert not (fixed & bare), f"这三条又变回裸数组了：{fixed & bare}"


def test_points_accounts_response_model_is_page() -> None:
    """R5-3：`list_points_accounts` 的 `response_model` 必须是 ``Page``（`31:67`）。

    ``EXEMPT`` 里的旧豁免已删除——若有人把它改回 ``response_model=list[...]``，
    参数化扫描和本条会同时红。
    """
    from sparkrise.modules.account.api.routes import billing as _billing
    from sparkrise.modules.account.api.routes.pagination import Page as _Page

    route = next(
        r for r in _app.routes
        if isinstance(r, APIRoute)
        and r.endpoint is _billing.list_points_accounts
    )
    rm = route.response_model
    # FastAPI 会把泛型 ``Page[X]`` 落成具体子类：origin 在 pydantic 的泛型元数据里
    origin = typing.get_origin(rm) or (
        getattr(rm, "__pydantic_generic_metadata__", {}) or {}
    ).get("origin")
    assert origin is _Page, (
        f"response_model 应为 Page[PointsAccountView]，实际 {rm!r}"
    )
    assert "items" in route.response_model.model_fields
    assert "next_cursor" in route.response_model.model_fields
    assert "total" not in route.response_model.model_fields, "31:11 不给 total"


def test_points_accounts_legacy_branch_only_without_pagination_params() -> None:
    """兼容期裸数组分支只在「未带 limit 且未带 cursor」时触发（R5-3）。

    完整 HTTP 形状（旧路径仍为数组、新路径为 Page）见
    `test_ac11_pagination.py`；这里锁判定函数本身，防止兼容分支吞掉新契约。
    """
    from types import SimpleNamespace

    from sparkrise.modules.account.api.routes import billing as _billing

    def req(query):
        return SimpleNamespace(query_params=query)

    pred = _billing._is_legacy_points_request
    assert pred(req({})) is True, "无分页参数 → 旧裸数组"
    assert pred(req({"limit": "50"})) is False, "带 limit → Page"
    assert pred(req({"cursor": "x"})) is False, "带 cursor → Page"
    assert pred(req({"limit": "50", "cursor": "x"})) is False
    assert pred(SimpleNamespace()) is False, "直接函数调用（无 HTTP query）按新契约走 Page"
