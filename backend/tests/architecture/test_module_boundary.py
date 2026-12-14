"""架构边界测试：验证 `AGENTS.md` 的硬性约束。

`AGENTS.md` 第 22 行原文：

> 一个业务库 sparkrise，模块表前缀 account_/asset_/...／ai_/conversation_；
> **模块 Repository/ORM/Session/事务私有，跨模块只本地 typed port/安全
> DTO/本地 Outbox-Inbox，禁止跨模块 SQL JOIN/FK/共享 Session。**

本文件把这些约束变成可执行断言。它们不会因为业务逻辑对不对而失败，
只会因为「有人跨模块写 SQL」而失败——这类问题在 code review 里很容易漏。

## 检查的四个边界

| # | 边界 | 检查方式 |
| --- | --- | --- |
| 1 | 模块内 SQL 只能碰本模块表 | 扫描源码里的表名 |
| 2 | `common/` 不得引用任何模块 | import 分析 |
| 3 | `runtime/` 不得引用任何模块 | import 分析 |
| 4 | 模块间不得互相 import infrastructure | import 分析 |
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parents[2]
SRC = BACKEND / "src" / "sparkrise"
MODULES_DIR = SRC / "modules"

#: 九个业务模块
MODULES: tuple[str, ...] = (
    "account", "asset", "plan", "production", "distribution",
    "insight", "viral", "ai", "conversation",
)

#: 不属于任何模块的公共表前缀（`common/` 自己维护的）
SHARED_TABLES: frozenset[str] = frozenset(
    {
        "information_schema",
        "dual",
        "schema_version",
    }
)


def _iter_py(root: Path):
    for p in root.rglob("*.py"):
        yield p


def _table_of(module: str) -> str:
    """``plan`` -> ``plan_``（表前缀）。"""
    return f"{module}_"


def _sql_literals(src: str) -> list[str]:
    """提取源码里的 SQL 字符串（含 f-string 的静态部分）。"""
    try:
        tree = ast.parse(src)
    except SyntaxError:
        return []
    out: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            v = node.value
            # 只保留看起来像 SQL 的（含关键字 + 表名模式）
            if re.search(r"\b(SELECT|INSERT\s+INTO|UPDATE|DELETE\s+FROM)\b", v, re.I):
                out.append(v)
    return out


def _tables_in_sql(sql: str) -> set[str]:
    """从 SQL 里抠出被引用的表名。"""
    pat = re.compile(
        r"\b(?:FROM|JOIN|INTO|UPDATE)\s+`?([a-z0-9_]+)`?", re.I
    )
    out = set()
    for m in pat.finditer(sql):
        t = m.group(1).lower()
        if t in SHARED_TABLES:
            continue
        out.add(t)
    return out


class TestModuleTableIsolation:
    """**模块内 SQL 只能碰本模块的表**（`AGENTS.md` 硬边界）。"""

    @pytest.mark.parametrize("module", MODULES)
    def test_no_cross_module_tables(self, module: str) -> None:
        """每个模块的源码里，SQL 引用的表名必须带本模块前缀。

        **例外**：`common/` 提供的跨模块能力（如 `asset_library` 被
        plan 引用做外键）——这类是「逻辑引用」，通过 port 或已知的
        只读查询实现。本测试只报**明显违规**（引用了其它模块的表前缀）。
        """
        mod_dir = MODULES_DIR / module
        if not mod_dir.exists():
            pytest.skip(f"{module} 无源码")

        own = _table_of(module)
        violations: list[tuple[str, str, str]] = []

        for py in _iter_py(mod_dir):
            src = py.read_text(encoding="utf-8", errors="replace")
            for sql in _sql_literals(src):
                for t in _tables_in_sql(sql):
                    if t.startswith(own):
                        continue
                    # 判断是否属于其它业务模块
                    for other in MODULES:
                        if other == module:
                            continue
                        if t.startswith(_table_of(other)):
                            violations.append(
                                (str(py.relative_to(BACKEND)), t, sql[:80])
                            )
                            break

        assert not violations, (
            f"模块 {module} 有跨模块 SQL：\n"
            + "\n".join(f"  {f}: 引用 {t}" for f, t, _ in violations[:10])
        )


class TestCommonIndependence:
    """``common/`` **不得引用任何业务模块**。

    `common/` 是九模块共用的基础设施（db / outbox / workflow / ops）。
    它一旦 import 某个模块，就会形成反向依赖——那个模块的改动
    会波及全部其余八个模块。
    """

    def test_no_module_imports(self) -> None:
        common = SRC / "common"
        violations: list[tuple[str, str]] = []
        for py in _iter_py(common):
            src = py.read_text(encoding="utf-8", errors="replace")
            for m in re.finditer(
                r"from\s+sparkrise\.modules\.(\w+)", src
            ):
                violations.append((str(py.relative_to(BACKEND)), m.group(1)))
            for m in re.finditer(
                r"import\s+sparkrise\.modules\.(\w+)", src
            ):
                violations.append((str(py.relative_to(BACKEND)), m.group(1)))
        assert not violations, "common 引用了业务模块:\n" + "\n".join(
            f"  {f} -> {m}" for f, m in violations[:10]
        )


class TestRuntimeIndependence:
    """``runtime/`` 的 ``control.py`` **不得引用业务模块**。

    `control.py` 只认 `ScanPort` Protocol，装配由 `scan_ports.py` 完成。
    其它 runtime 文件（tasks / celery_app）同理不应依赖具体模块实现。
    """

    def test_control_has_no_module_import(self) -> None:
        src = (SRC / "runtime" / "control.py").read_text(encoding="utf-8")
        assert "from sparkrise.modules" not in src
        assert "import sparkrise.modules" not in src

    def test_celery_app_has_no_module_import(self) -> None:
        src = (SRC / "runtime" / "celery_app.py").read_text(encoding="utf-8")
        assert "from sparkrise.modules" not in src


class TestModuleBoundary:
    """模块之间**不得互相 import infrastructure**（实现细节）。

    跨模块只允许：
    - `application/ports` 的 typed port
    - `contracts` 的 DTO
    - 本地 Outbox/Inbox（通过 `common/`）
    """

    @pytest.mark.parametrize("module", MODULES)
    def test_no_other_module_infrastructure_import(self, module: str) -> None:
        mod_dir = MODULES_DIR / module
        if not mod_dir.exists():
            pytest.skip(f"{module} 无源码")

        violations: list[tuple[str, str]] = []
        for py in _iter_py(mod_dir):
            src = py.read_text(encoding="utf-8", errors="replace")
            for m in re.finditer(
                r"from\s+sparkrise\.modules\.(\w+)\.infrastructure", src
            ):
                other = m.group(1)
                if other != module:
                    violations.append((str(py.relative_to(BACKEND)), other))

        assert not violations, (
            f"模块 {module} 引用了其它模块的 infrastructure:\n"
            + "\n".join(f"  {f} -> {o}" for f, o in violations[:10])
        )


class TestRepositoryPrivacy:
    """**Repository/Session 不得跨模块共享**。

    检查：模块的仓储文件里引用的表名必须都是本模块的
    （与 `TestModuleTableIsolation` 同一约束，但只看 `persistence` 目录，
    因为那里是最容易写跨模块 SQL 的地方）。
    """

    @pytest.mark.parametrize("module", MODULES)
    def test_persistence_layer_is_private(self, module: str) -> None:
        pers = MODULES_DIR / module / "infrastructure" / "persistence"
        if not pers.exists():
            pytest.skip(f"{module} 无 persistence")

        own = _table_of(module)
        violations: list[str] = []
        for py in _iter_py(pers):
            src = py.read_text(encoding="utf-8", errors="replace")
            for sql in _sql_literals(src):
                for t in _tables_in_sql(sql):
                    if t.startswith(own):
                        continue
                    for other in MODULES:
                        if other != module and t.startswith(_table_of(other)):
                            violations.append(f"{py.name}: {t}")
                            break
        assert not violations, (
            f"{module} 的 persistence 层有跨模块 SQL: {violations[:5]}"
        )


class TestNoSharedSessionAcrossModules:
    """**禁止共享 Session**。

    检查：一个文件里不应同时出现两个不同模块的前缀表名
    （那意味着同一条 SQL 或同一个文件跨了两个模块）。
    """

    @pytest.mark.parametrize("module", MODULES)
    def test_no_multi_module_file(self, module: str) -> None:
        mod_dir = MODULES_DIR / module
        if not mod_dir.exists():
            pytest.skip(f"{module} 无源码")

        own = _table_of(module)
        for py in _iter_py(mod_dir):
            src = py.read_text(encoding="utf-8", errors="replace")
            prefixes: set[str] = set()
            for sql in _sql_literals(src):
                for t in _tables_in_sql(sql):
                    if t.startswith(own):
                        prefixes.add(module)
                    for other in MODULES:
                        if other != module and t.startswith(_table_of(other)):
                            prefixes.add(other)
            # 允许 1 个（本模块）；出现别的模块前缀说明跨了
            others = prefixes - {module}
            assert not others, (
                f"{py.name} 同时引用 {module} 与 {sorted(others)} 的表"
            )
