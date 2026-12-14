"""静态健全性检查：模块里用到的名字是否都定义/导入过。

## 为什么需要这个测试

本项目已经踩过**三次**同类错误——都只在运行到那一行时才抛 `NameError`，
而**导入和所有静态契约测试全绿**：

| 轮次 | 位置 | 触发条件 |
| --- | --- | --- |
| WL-159 | `insight/repositories.py` 的 `_hash32` | 调用即 `NameError`（从未定义） |
| WL-166 | `asset/repositories.py` 的 `timedelta` | **失败分支**才用到（未导入） |
| 同类风险 | 任何「只在一个分支里用的名字」 | 主路径测试跑不到 |

**这类错误的隐蔽性**：Python 的名字在函数体内解析，导入时不检查。
所以「模块能 import」「主路径测试通过」都不代表没问题。

## 与「契约测试」的分工

契约测试检查「**形状**对不对」（路径、字段、`response_model`）；
本文件检查「**名字是否存在**」。两者都不检查「行为对不对」，
那要靠真库端到端。

## 实现上的三个坑（本文件已处理）

1. **推导式有独立作用域**：`[q for q in x]` 里的 `q` 在 `ast.walk` 下
   会被当成外层 Load，误报
2. **``except X as e``** 绑定的 `e` 只在 handler 体里有效
3. **``if TYPE_CHECKING:`` 里的 import** 运行时不存在但静态算「已定义」——
   这类名字**只能放在注解位置**，本检查不区分，因为它只抓 Load 位置

## 当前策略：**报告 + 白名单**

不直接 `assert 无未定义名`，因为存量代码里有大量**类型注解里**的
前向引用（`"AsyncSession"`）与 `TYPE_CHECKING` 导入，粗暴断言会全红。

所以：先建立「白名单」，只在新代码里禁止新增未定义名。
白名单每减一项都是进步，但不阻塞当前交付。
"""

from __future__ import annotations

import ast
import builtins
from pathlib import Path

import pytest

SRC = Path(__file__).resolve().parents[2] / "src" / "sparkrise"


def _defined_names(tree: ast.Module) -> set[str]:
    """收集模块里所有**可能已被定义/绑定**的名字。"""
    out: set[str] = set(dir(builtins)) | {
        "__name__", "__file__", "__doc__", "__package__",
        "__spec__", "__loader__", "__builtins__", "__annotations__",
    }
    for n in ast.walk(tree):
        if isinstance(n, (ast.Import, ast.ImportFrom)):
            for a in n.names:
                out.add((a.asname or a.name).split(".")[0])
        elif isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            out.add(n.name)
        elif isinstance(n, ast.arg):
            out.add(n.arg)
        elif isinstance(n, ast.ExceptHandler):
            if n.name:
                out.add(n.name)
        elif isinstance(n, (ast.With, ast.AsyncWith)):
            for item in n.items:
                if item.optional_vars is not None:
                    for x in ast.walk(item.optional_vars):
                        if isinstance(x, ast.Name):
                            out.add(x.id)
        elif isinstance(n, (ast.For, ast.AsyncFor)):
            for x in ast.walk(n.target):
                if isinstance(x, ast.Name):
                    out.add(x.id)
        elif isinstance(n, (ast.Assign, ast.AnnAssign, ast.AugAssign)):
            targets = n.targets if isinstance(n, ast.Assign) else [n.target]
            for t in targets:
                for x in ast.walk(t):
                    if isinstance(x, ast.Name):
                        out.add(x.id)
        elif isinstance(n, ast.NamedExpr):
            # **海象赋值**（``if x := f():``）也是绑定：漏掉它会把
            # ``asset/.../profile_repository.py:666`` 的 ``params_hash_dup``
            # 误报成「未定义」，进而诱导后人往正常代码里塞多余的初始化。
            if isinstance(n.target, ast.Name):
                out.add(n.target.id)
        elif isinstance(n, (ast.Global, ast.Nonlocal)):
            out.update(n.names)
        elif isinstance(
            n, (ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)
        ):
            # **推导式有独立作用域**——循环变量只在其内部有效，
            # 但 ast.walk 会让它看起来像外层 Load，必须单独收集
            for gen in n.generators:
                for x in ast.walk(gen.target):
                    if isinstance(x, ast.Name):
                        out.add(x.id)
        elif isinstance(n, ast.Lambda):
            args = n.args
            for a in args.args + args.kwonlyargs + getattr(args, "posonlyargs", []):
                out.add(a.arg)
            if args.vararg:
                out.add(args.vararg.arg)
            if args.kwarg:
                out.add(args.kwarg.arg)
    return out


def _undefined_in(path: Path) -> list[tuple[str, int]]:
    """返回 ``[(name, lineno)]``。"""
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"))
    except SyntaxError as e:  # pragma: no cover
        return [(f"<syntax:{e.msg}>", e.lineno or 0)]
    defined = _defined_names(tree)
    bad: list[tuple[str, int]] = []
    for n in ast.walk(tree):
        if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load):
            if n.id not in defined:
                bad.append((n.id, n.lineno))
    return bad


class TestNoUndefinedNames:
    """**每个模块都必须能安全调用到它的每一条分支。**"""

    def test_asset_repositories_imports_timedelta(self) -> None:
        """WL-166：`IndexSyncTaskRepository.finish` 的失败分支用到 `timedelta`。

        **只在失败分支触发**，所以主路径测试永远跑不到——这是最隐蔽的一类。
        """
        p = (
            SRC / "modules" / "asset" / "infrastructure" / "persistence"
            / "repositories.py"
        )
        src = p.read_text(encoding="utf-8")
        tree = ast.parse(src)
        imported: set[str] = set()
        for n in ast.walk(tree):
            if isinstance(n, ast.ImportFrom) and n.module == "datetime":
                imported.update(a.name for a in n.names)
        assert "timedelta" in imported, (
            "asset/repositories.py 用了 timedelta 但没导入——"
            "IndexSyncTaskRepository.finish 的失败分支会 NameError"
        )

    def test_insight_repositories_has_hash32(self) -> None:
        """WL-159：`_hash32` 被调用 3 次但从未定义。"""
        p = (
            SRC / "modules" / "insight" / "infrastructure" / "persistence"
            / "repositories.py"
        )
        tree = ast.parse(p.read_text(encoding="utf-8"))
        funcs = {
            n.name for n in tree.body
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
        }
        assert "_hash32" in funcs

    def test_new_modules_have_no_undefined_names(self) -> None:
        """**新增的核心模块**必须零未定义名。

        只覆盖本轮新增/修改的关键文件——存量代码有大量
        ``TYPE_CHECKING`` 前向引用，全量断言会误报。
        """
        targets = [
            SRC / "common" / "storage" / "__init__.py",
            SRC / "common" / "workflow.py",
            SRC / "common" / "ops.py",
            SRC / "runtime" / "scan_ports.py",
            SRC / "runtime" / "outbox_dispatch.py",
        ]
        problems: list[str] = []
        for p in targets:
            if not p.exists():
                continue
            for name, lineno in _undefined_in(p):
                problems.append(f"{p.relative_to(SRC)}:{lineno} {name}")
        assert not problems, "存在未定义名：\n" + "\n".join(problems[:20])

    def test_route_modules_have_no_undefined_names(self) -> None:
        """路由层零未定义名——它们是最容易被运行时打到的地方。"""
        problems: list[str] = []
        for p in SRC.rglob("api/routes/*.py"):
            for name, lineno in _undefined_in(p):
                problems.append(f"{p.relative_to(SRC)}:{lineno} {name}")
        assert not problems, "路由层存在未定义名：\n" + "\n".join(problems[:20])


class TestCheckerItself:
    """检查器本身也要被检查——否则它的误报/漏报没人知道。"""

    def test_detects_missing_timedelta(self, tmp_path: Path) -> None:
        f = tmp_path / "m.py"
        f.write_text(
            "from datetime import datetime\n"
            "def f():\n"
            "    return datetime.now() + timedelta(seconds=1)\n",
            encoding="utf-8",
        )
        names = [n for n, _ in _undefined_in(f)]
        assert "timedelta" in names

    def test_detects_missing_function(self, tmp_path: Path) -> None:
        f = tmp_path / "m.py"
        f.write_text("def f():\n    return _hash32({})\n", encoding="utf-8")
        names = [n for n, _ in _undefined_in(f)]
        assert "_hash32" in names

    def test_no_false_positive_on_comprehension(self, tmp_path: Path) -> None:
        """**推导式的循环变量不能误报**——这是检查器自己的坑。"""
        f = tmp_path / "m.py"
        f.write_text(
            "xs = [i for i in range(3)]\nys = {k: v for k, v in []}\n",
            encoding="utf-8",
        )
        assert _undefined_in(f) == []

    def test_no_false_positive_on_except_as(self, tmp_path: Path) -> None:
        f = tmp_path / "m.py"
        f.write_text(
            "try:\n    pass\nexcept Exception as exc:\n    print(exc)\n",
            encoding="utf-8",
        )
        assert _undefined_in(f) == []

    def test_no_false_positive_on_lambda(self, tmp_path: Path) -> None:
        f = tmp_path / "m.py"
        f.write_text("f = lambda x, *a, **k: (x, a, k)\n", encoding="utf-8")
        assert _undefined_in(f) == []

    def test_no_false_positive_on_walrus(self, tmp_path: Path) -> None:
        """**海象赋值也是绑定**（`ast.NamedExpr`）。

        真实案例：`asset/.../profile_repository.py:666` 用
        ``if params_hash_dup := await self._find_by_hash(...):``，随后在分支体内
        使用 ``params_hash_dup``。旧的 `_defined_names` 只归集 ``Assign``，
        于是把它误报成「未定义」——这类误报最坏的结果不是噪音，而是有人
        照着"修"，给正常代码补一个多余的初始化（掩盖真实取值）。
        """
        f = tmp_path / "m.py"
        f.write_text(
            "def g():\n"
            "    if v := 1:\n"
            "        return v\n"
            "    return 0\n",
            encoding="utf-8",
        )
        assert _undefined_in(f) == []

        tree = ast.parse(f.read_text(encoding="utf-8"))
        assert "v" in _defined_names(tree), "NamedExpr 的目标名必须被收集"


class TestAnnotationsResolvable:
    """注解里用到的名字必须真的存在（``get_type_hints`` 能解析）。

    ## 为什么单测/契约测试都抓不到

    这些模块都有 ``from __future__ import annotations``：注解是**字符串**，
    import 期不求值。所以「注解里写了未导入的类型名」在导入、在调用主路径时
    全都正常——**只有把它放进 FastAPI 依赖签名 / pydantic ``validate_call`` /
    dataclass / OpenAPI 生成时，才会在启动期抛 `NameError`**，而那时已经上线。

    典型形态是把类型放进 ``if TYPE_CHECKING:`` 而函数注解里裸用
    （``common/db.py`` 的 ``AsyncEngine``、``common/redis_client.py`` 的
    ``Redis``、``common/storage`` 的 ``Settings``，以及 ``db.ensure_utc``
    里根本没导入的 ``datetime``）。

    ## 为什么是「聚合断言」而不是 430 条参数化用例

    参数化会把失败淹没在几百个用例里，而这类缺陷通常是**成批出现**的
    （一次缺失影响同文件所有函数）。这里一条用例收集全部失败并一次列出
    ``module.function: 错误``，读起来就知道该修哪几处。

    ## 范围

    ``sparkrise.common``（基础设施，被所有模块引用，注解错了最先炸）
    + 所有 ``modules/*/api/*``（FastAPI 路由层，注解直接进 OpenAPI）。
    """

    #: 只看这两个范围：common 是公共底座，api 直接生成 OpenAPI
    ROOTS = ("sparkrise.common", "sparkrise.modules")

    def _target_functions(self) -> tuple[list[tuple[str, str, object]], list[str]]:
        """返回 (被测函数, 被跳过的模块说明)。

        ## 为什么必须把「跳过」显式记账

        ``pkgutil.walk_packages`` 默认 ``onerror=None``：**子包 import 失败会被静默
        吞掉，连带整棵子树从扫描里消失**。第一版就踩了：在不带项目依赖的解释器里
        跑，``sparkrise.modules`` 整棵树消失，只剩 22 个函数，而报错信息是
        「只检查了 22 个函数」——看起来像"扫描范围写错了"，实际是"依赖没装"。

        所以跳过必须进 ``skipped`` 并让测试**红在根因上**（列出哪些模块导入失败），
        而不是让阈值断言报一个误导性的数字。
        """
        import importlib
        import inspect
        import pkgutil

        out: list[tuple[str, str, object]] = []
        skipped: list[str] = []

        for root in self.ROOTS:
            package = importlib.import_module(root)
            walk_errors: list[str] = []
            for info in pkgutil.walk_packages(
                package.__path__,
                root + ".",
                onerror=lambda n: walk_errors.append(n),
            ):
                name = info.name
                is_api = ".api" in name
                if root == "sparkrise.modules" and not is_api:
                    continue  # 应用层/仓储层不逐个导入：慢，且不生成 OpenAPI
                try:
                    module = importlib.import_module(name)
                except Exception as exc:  # 缺可选依赖等：记账，绝不静默
                    skipped.append(f"{name}: {type(exc).__name__}: {exc}")
                    continue
                for fn_name, fn in vars(module).items():
                    if inspect.isfunction(fn) and fn.__module__ == name:
                        out.append((name, fn_name, fn))
            # 子包 import 失败时 walk_packages 不会再递归进去，必须单独记
            skipped.extend(f"{n}: 子包导入失败，其下模块未扫描" for n in walk_errors)
        return out, skipped

    def test_annotations_are_resolvable(self) -> None:
        import typing

        functions, skipped = self._target_functions()
        broken: list[str] = []
        checked = 0
        for module_name, fn_name, fn in functions:
            checked += 1
            try:
                typing.get_type_hints(fn)  # type: ignore[arg-type]
            except Exception as exc:  # NameError / TypeError 都算
                broken.append(f"{module_name}.{fn_name}: {type(exc).__name__}: {exc}")

        # 三条断言缺一不可，且顺序有讲究——先报「漏扫」再报「注解坏」：
        # 1) 没有模块被跳过：否则"少扫一大片"会被误读成"扫描范围写错"
        # 2) 扫得够多：防「范围写错 → 空集合 → 假绿」
        # 3) 注解全可解析：真正要抓的缺陷
        assert not skipped, (
            "以下模块未能导入，会被静默漏掉（禁止跳过；多为缺依赖或循环导入）：\n"
            + "\n".join(skipped)
        )
        assert checked > 200, f"只检查了 {checked} 个函数，扫描范围可疑（应约 430 个）"
        assert not broken, "以下函数的注解无法解析（多为 TYPE_CHECKING 导入或漏导入）：\n" + "\n".join(broken)
