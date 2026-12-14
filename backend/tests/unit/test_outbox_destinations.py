"""Outbox ``destination`` 不变量：**每一处都必须是 Celery 认识的任务名**。

## 守的是什么

``common/outbox.py`` 的 ``destination`` 约定是 **Celery 任务名**，投递泵
（``runtime/outbox_dispatch.CeleryTransport``）把它直接交给
``app.send_task``。Celery **不会**对未知名字报错：消息进 Redis、没有任何
worker 认领、而 outbox 却被打成 ``sent``——「事件没人消费」被伪装成「投递
成功」。所以投递器在发之前先校验名字是否在
``all_task_names()``（13 个队列任务名 + ``EXTRA_TASK_SPECS``）里，不在就抛
``UnroutableDestination``，由投递器转 ``dead``。

**写成模块名**（如 ``destination="asset"``）是这里最容易犯的错：读起来像
「发给 asset 域」，实际是一串不存在的任务名。`PL-08` 就是这么死的——
事件 3 秒内转 ``dead``，导出永远不会发生。

## 为什么扫源码而不是只测一处

一个模块写对不代表别的模块写对。本仓历史上至少有两处仍然写成模块名
（见 :data:`KNOWN_UNROUTABLE`，都是「动作归别的域、那个域还没有消费者」的
跨域事件）。这条测试把它们**逐个钉死**：

- 新增一处不可路由的 destination → 红（必须当场改对或登记理由）
- 修好一处（不再出现在源码里）→ 也红（必须从名单里删掉，名单不许陈旧）

## 为什么名单而不是直接改对

那两处事件的**消费方根本不存**（asset 的层级变更通知、insight → plan 的
应用建议命令）。把它们改成一个「已注册但没人实现业务」的任务名，只是把
「投递失败、转 dead、运维 grep 得到」换成「投递成功、无人处理、谁也看不见」——
比现在更糟。所以留 ``dead`` 这个**响亮的**失败，并在名单里写明缺口。
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

from sparkrise.common.workflow import RUN_DISPATCH_TASKS
from sparkrise.runtime.celery_app import EXTRA_TASK_SPECS, QUEUE_REGISTRY, all_task_names

BACKEND = Path(__file__).resolve().parents[2]
SRC = BACKEND / "src" / "sparkrise"

#: **已知且有意保留**的不可路由 destination（写成模块名）。
#:
#: 键是 ``(相对 src 的路径, destination 字面量)``，值是它「为什么还没改对」
#: **以及不做的后果**。这份名单**必须与源码里实际扫到的违规逐条相等**：
#: 多一条（已修好）或少一条（新违规）都会红。
#:
#: ## 名单只允许变短（见 ``test_known_unroutable_may_only_shrink``）
#:
#: 新增条目 = 给一个新的「投不出去的事件」开后门。所以新增必须同时满足：
#: ① 在 ``deliverables/08-未完成工作与遗留问题台账.md`` 登记条目号（写进理由里），
#: ② 把 ``FROZEN_KNOWN_UNROUTABLE`` 一起改（这一步是有意的摩擦，逼人想清楚）。
#:
#: ## 为什么不在本次一并改对
#:
#: 消费方**根本不存在**。把名字改成一个「已注册但没人实现业务」的任务名，
#: 只是把 **dead（投递失败、运维 grep 得到）** 换成 **sent（投递成功、无人处理）**——
#: 从「响亮的失败」变成「无声的漏」，比现状更糟。
KNOWN_UNROUTABLE: dict[tuple[str, str], str] = {
    # ---- 严重度 P1：功能缺失（用户看到成功，业务没发生）----
    ("modules/insight/api/routes/reports.py", "plan"): (
        "【P1 功能缺失，非「待接线」】IN-07 应用建议：insight 已建 "
        "run(insight.suggestion.apply) + 返回 202，但真正改 plan 的那一步在 plan 域"
        "**没有任何消费者**（plan 模块 grep `suggestion` 只命中 bgm_suggestion / "
        "cover_suggestion 两个脚本字段名）。destination=\"plan\" 不是任务名 → "
        "CeleryTransport 抛 UnroutableDestination → 事件直转 dead，而 "
        "RUN_EXECUTOR_DEFERRED 也没给这个 run 登记执行器 → run 被领后停在 running。"
        "**后果：用户看到「已应用」，目标计划一个字都没变**（两条独立失败同时发生）。"
        "改 destination 治不了这个病，要补 plan 侧的应用处理器。见 08 台账。"
    ),
    # ---- 严重度 P3：传播缺口（业务动作本身已完成）----
    ("modules/asset/api/routes/hierarchy.py", "asset.hierarchy"): (
        "【P3 传播缺口】资产树变更广播（event_type=asset.hierarchy.<op>）：改树的"
        "**动作本身已在同一事务里完成**，这条事件只用于把变更传播给下游（索引重建/"
        "缓存失效）。无消费者 → 转 dead，后果是「下游依赖该广播的派生数据不会刷新」，"
        "**不会出现「用户看到成功但变更没生效」**。风险低于 insight→plan 那条；"
        "将来接索引重建时按 sr.asset.index.batch 或新任务名登记。见 08 台账。"
    ),
}

#: 冻结基线：名单**只能从这里删，不能新增**。
#:
#: 与 :data:`KNOWN_UNROUTABLE` 分开存一份，是为了让「新增」必须改两处——
#: 一次手滑改不出新的后门。变异：往 ``KNOWN_UNROUTABLE`` 加一条而不动这里 → 红。
FROZEN_KNOWN_UNROUTABLE: frozenset[tuple[str, str]] = frozenset(
    {
        ("modules/insight/api/routes/reports.py", "plan"),
        ("modules/asset/api/routes/hierarchy.py", "asset.hierarchy"),
    }
)


def _iter_py(root: Path):
    for path in root.rglob("*.py"):
        yield path


def _str_constant(node: ast.AST) -> str | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    return None


def _module_constants(tree: ast.Module) -> dict[str, str]:
    """文件顶层 ``NAME = "literal"`` → {NAME: literal}（用于 ``destination=CONST``）。"""
    out: dict[str, str] = {}
    for node in tree.body:
        if isinstance(node, (ast.Assign, ast.AnnAssign)):
            value = node.value
            literal = _str_constant(value) if value is not None else None
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            if literal is None:
                continue
            for target in targets:
                if isinstance(target, ast.Name):
                    out[target.id] = literal
    return out


def destination_sites() -> list[tuple[str, str, int]]:
    """扫出所有 ``destination=`` 的**静态可判定**取值。

    返回 ``(相对 src 的路径, destination, 行号)``。

    - ``destination="..."`` → 直接取字面量
    - ``destination=SOME_CONST`` → 取同文件顶层常量（``ai.call.finished`` 走这条）
    - ``destination=<函数参数/变量>`` → 静态判不出，跳过（``common/workflow.py``
      的派发链路属于这种，由 ``test_run_dispatch_task_names_are_registered`` 兜住）
    """
    sites: list[tuple[str, str, int]] = []
    for path in _iter_py(SRC):
        try:
            tree = ast.parse(path.read_text(encoding="utf-8", errors="replace"))
        except SyntaxError:  # pragma: no cover - 源码本身坏掉轮不到本测试
            continue
        constants = _module_constants(tree)
        rel = path.relative_to(SRC).as_posix()
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            for kw in node.keywords:
                if kw.arg != "destination":
                    continue
                literal = _str_constant(kw.value)
                if literal is None and isinstance(kw.value, ast.Name):
                    literal = constants.get(kw.value.id)
                if literal is not None:
                    sites.append((rel, literal, kw.value.lineno))
    return sites


class TestEveryDestinationIsRoutable:
    def test_site_scan_is_not_empty(self) -> None:
        """扫描器本身不能失效（否则后面的断言全是空转）。"""
        sites = destination_sites()
        assert len(sites) >= 3, f"只扫到 {len(sites)} 处 destination，扫描器坏了"
        # 关键点必须在场：`PL-08` 的导出命令
        pairs = {(f, d) for f, d, _ in sites}
        assert ("modules/plan/api/routes/plans.py", "sr.plan.export") in pairs
        # 注：``ai`` 侧写的是 ``destination=DESTINATION_CALL_FINISHED``（跨模块
        # import 的常量）与 ``destination=<函数参数>``，静态判不出取值——
        # 那种写法由 ``all_task_names()`` 的注册断言与 ai 自己的用例兜住。
        assert any(d == "asset.hierarchy" for _, d in pairs), "至少应扫到 known 违规"

    def test_every_destination_is_a_registered_task_name(self) -> None:
        """**不变量**：destination ∈ ``all_task_names()``。

        变异：把 ``plans.py`` 的 ``destination="sr.plan.export"`` 改回
        ``"asset"`` → 红（``asset`` 不是任务名，投递会转 dead）。
        """
        registered = all_task_names()
        violations = sorted(
            (rel, dest, line)
            for rel, dest, line in destination_sites()
            if dest not in registered and (rel, dest) not in KNOWN_UNROUTABLE
        )
        assert not violations, (
            "这些 destination 不是已注册的 Celery 任务名（投递会抛 "
            "UnroutableDestination 并转 dead）：\n"
            + "\n".join(f"  {rel}:{line} -> {dest!r}" for rel, dest, line in violations)
        )

    def test_known_unroutable_is_exact(self) -> None:
        """已知违规名单必须与源码**逐条相等**（棘轮：修好就得删条目）。

        变异：修好 ``reports.py`` 的 ``destination="plan"`` 但不删名单 → 红；
        新增一处模块名 destination → 上一条红。
        """
        registered = all_task_names()
        found = {
            (rel, dest)
            for rel, dest, _ in destination_sites()
            if dest not in registered
        }
        assert found == set(KNOWN_UNROUTABLE), (
            "已知不可路由名单与源码不一致：\n"
            f"  名单里多出（已修好，请删除条目）：{sorted(set(KNOWN_UNROUTABLE) - found)}\n"
            f"  源码新增（请修对或登记理由）：{sorted(found - set(KNOWN_UNROUTABLE))}"
        )

    def test_known_unroutable_may_only_shrink(self) -> None:
        """**方向性**：名单只允许减少，不允许增加。

        为什么不能只写「长度 <= 2」：那等于「只要总数没超，随便换一条进去」
        ——删掉一条已修好的、再加一条新的漏配，长度不变，测试照绿，后门就这样开了。
        所以断言的是**集合包含关系**：当前名单必须是冻结基线的子集。

        新增一条必须同时改 ``FROZEN_KNOWN_UNROUTABLE``，并在理由里写 08 台账条目号
        ——这一步不是形式主义：它逼人回答「你确定要让这条事件永远投不出去吗」。

        变异：往 ``KNOWN_UNROUTABLE`` 加一条而不动冻结基线 → 红。
        """
        current = set(KNOWN_UNROUTABLE)
        frozen = set(FROZEN_KNOWN_UNROUTABLE)
        added = current - frozen
        assert not added, (
            f"名单只允许变短：新增 {sorted(added)} 必须先在 08 台账登记条目号，"
            "并把 FROZEN_KNOWN_UNROUTABLE 一起更新"
        )

    def test_known_unroutable_have_reasons(self) -> None:
        for key, reason in KNOWN_UNROUTABLE.items():
            # 理由必须写清「后果」，不能只说「还没做」：至少要交代严重度或后果
            assert len(reason) >= 20, f"{key} 的理由太短，等于没写"
            assert "后果" in reason or "P1" in reason or "P3" in reason, (
                f"{key} 的理由没写清后果/严重度，后来人看不出这是缺陷还是待接线"
            )


class TestPlanExportDestination:
    """`PL-08` 那条事件单独钉一遍（它是本次修复的主体）。"""

    def test_export_event_destination_is_the_registered_task_name(self) -> None:
        dests = {d for f, d, _ in destination_sites() if f.endswith("plans.py")}
        assert dests == {"sr.plan.export"}, dests
        assert "sr.plan.export" in all_task_names()

    def test_export_task_hosts_on_plan_main_queue(self) -> None:
        """宿主队列必须是 ``QUEUE_REGISTRY`` 里真实存在的那条（13 队列不变）。"""
        queue_names = {q.queue_name_for("dev") for q in QUEUE_REGISTRY}
        assert "sr.task.v1.dev.plan.plan.batch" in queue_names
        assert EXTRA_TASK_SPECS["sr.plan.export"] == ("plan", "plan", "batch")
        assert len(QUEUE_REGISTRY) == 13


class TestRunDispatchDestinations:
    """run 派发用的是**任务名但不进 EXTRA 之外的队列**，一并钉住。"""

    def test_every_run_dispatch_task_name_is_registered(self) -> None:
        registered = all_task_names()
        missing = sorted(
            task_name
            for task_name, _owner, _role, _lane in RUN_DISPATCH_TASKS.values()
            if task_name not in registered
        )
        assert not missing, f"派发任务名未注册（run 永远停在 queued）：{missing}"


def test_every_extra_task_name_has_a_handler() -> None:
    """已注册还不够：那个任务名必须有**业务处理器**，否则 worker 直接拒。

    ``runtime/tasks`` 的薄壳在没有处理器时抛 ``TaskNotRegisteredError``
    （显式失败，不假装成功），但那时消息已经离开 outbox 并被投递器打成
    ``sent``——「有人消费」是假的。所以装配层面就对齐。
    """
    from sparkrise.runtime.task_handlers import HANDLER_MAP

    missing = sorted(name for name in EXTRA_TASK_SPECS if name not in HANDLER_MAP)
    assert not missing, f"这些 EXTRA 任务名没有处理器（投出去也没人执行）：{missing}"
