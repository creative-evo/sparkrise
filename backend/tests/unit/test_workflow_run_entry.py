"""run **入口**的守门测试：任何建 run 的地方都必须写 ``RunStateChanged``。

## 守的是什么缺陷（真实发生过）

异步链路是四段：

1. 接口建 run，状态落 ``queued``；
2. **同事务**写一条 ``RunStateChanged`` Outbox 事件（``common/workflow.py``
   的 ``transition()`` 在 ``to_status='queued'`` 时调 ``enqueue_dispatch``）；
3. ``control`` 的投递泵把事件发成 ``sr.run.dispatch.<module>``；
4. ``common/run_dispatch.handle_run_dispatch`` 领租约 → 交执行器。

段 2 只要被绕过，段 3/4 就永远不会发生：**202 已返回、run 停在 queued、
执行器写好了也无人调用**。asset 模块早期自带的
``processing_repository.WorkflowRunRepository`` 就是这样——它
``INSERT ... status='queued'`` 就完事，于是 AS-16 的解析 run 一路空转
（工单 A/B 都补完了才被发现）。

## 三层断言（每层都能独立抓到一种回退）

| 断言 | 抓的回退 |
| --- | --- |
| 源码里 ``class WorkflowRunRepository`` **只允许**出现在 ``common/workflow.py`` | 谁再复制一份"直接 INSERT queued"的仓储 |
| 每一处 ``WorkflowRunRepository(...)`` 实例化都**必须带 module 参数**且 import 自 ``sparkrise.common.workflow`` | 有人换成无参的本地版（或 alias 绕过） |
| 对 ``RUN_DISPATCH_TASKS`` 覆盖的每个模块，真跑 ``start()`` 后 ``<mod>_outbox_event`` 必有一条 ``destination == 任务名`` 的 ``RunStateChanged`` | ``transition()`` 里的 enqueue 挂点被删/被条件化 |

第三层是真 SQL（表结构从 ``db/ddl-DB-0*.sql`` 转成 sqlite），不是替身编的。
"""

from __future__ import annotations

import ast
import re
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from sparkrise.common.workflow import (
    RUN_DISPATCH_TASKS,
    RUN_STATE_CHANGED_EVENT,
    WorkflowRunRepository,
)
from tests.unit._sqlite_session import SqliteDB, SqliteSession

SRC = Path(__file__).resolve().parents[2] / "src" / "sparkrise"
COMMON_WORKFLOW = SRC / "common" / "workflow.py"

TID = "t1"
WS = "ws1"
LIB = "lib1"


# ---------------------------------------------------------------------------
# 1. 源码扫描（不需要数据库）
# ---------------------------------------------------------------------------


def _py_files() -> list[Path]:
    return sorted(p for p in SRC.rglob("*.py"))


def _rel(path: Path) -> str:
    """相对 ``src/sparkrise`` 的 posix 路径；不在源码树内就退回文件名。"""
    try:
        return path.relative_to(SRC).as_posix()
    except ValueError:
        return path.name


def _classes_named(files: list[Path], name: str) -> list[str]:
    """返回定义了 ``name`` 类的文件（相对 ``src/sparkrise`` 的 posix 路径）。"""
    found: list[str] = []
    for path in files:
        tree = ast.parse(path.read_text(encoding="utf-8"))
        if any(isinstance(n, ast.ClassDef) and n.name == name for n in ast.walk(tree)):
            found.append(_rel(path))
    return found


def _calls_named(files: list[Path], name: str) -> list[tuple[str, int, int]]:
    """返回所有 ``name(...)`` 调用点：(相对路径, 行号, 位置参数个数)。"""
    out: list[tuple[str, int, int]] = []
    for path in files:
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Call):
                fn = node.func
                called = fn.attr if isinstance(fn, ast.Attribute) else getattr(fn, "id", None)
                if called == name:
                    out.append((_rel(path), node.lineno, len(node.args)))
    return out


def _imports_from(files: list[Path], module: str) -> list[str]:
    """哪些文件 ``from <module> import ...``（返相对路径列表）。"""
    out: list[str] = []
    for path in files:
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module == module:
                out.append(_rel(path))
                break
    return out


def test_workflow_run_repository_is_defined_exactly_once() -> None:
    """``WorkflowRunRepository`` **只许有一份**（common 那份）。

    两份实现的后果不是"代码重复"那么轻：模块那份不知道状态机、不写
    Outbox 事件，用它建的 run 永远不会被派发。本仓已删掉 asset 的第二份。
    """
    defs = _classes_named(_py_files(), "WorkflowRunRepository")
    assert defs == ["common/workflow.py"], (
        f"WorkflowRunRepository 必须只有 common/workflow.py 一份，实际：{defs}"
    )


def test_every_instantiation_passes_the_module() -> None:
    """所有实例化都要带 module：无参调用只能指向已删除的本地版。"""
    calls = [
        (f, line)
        for f, line, nargs in _calls_named(_py_files(), "WorkflowRunRepository")
        if nargs == 0
    ]
    assert not calls, (
        "以下位置无参实例化 WorkflowRunRepository（模块本地版已删除，"
        f"请改用 sparkrise.common.workflow.WorkflowRunRepository('<module>')）：{calls}"
    )


def test_instantiation_sites_import_the_common_repository() -> None:
    """凡是用到它的文件，都必须从 ``sparkrise.common.workflow`` import。"""
    users = {f for f, _line, _n in _calls_named(_py_files(), "WorkflowRunRepository")}
    importers = set(_imports_from(_py_files(), "sparkrise.common.workflow"))
    missing = sorted(users - importers - {"common/workflow.py"})
    assert not missing, (
        f"这些文件用了 WorkflowRunRepository 但不是从 common.workflow import 的：{missing}"
    )


def _modules_with_run_table() -> set[str]:
    """DDL 里有 ``<mod>_workflow_run`` 表的模块（唯一事实来源）。"""
    text = "".join(
        p.read_text(encoding="utf-8", errors="replace")
        for p in sorted((SRC.parents[2] / "db").glob("ddl-DB-0*.sql"))
    )
    return {
        m.removesuffix("_workflow_run")
        for m in re.findall(r"CREATE TABLE IF NOT EXISTS `([a-z_]+_workflow_run)`", text)
    }


def test_all_run_creating_modules_have_a_dispatch_target() -> None:
    """有 run 表的模块必须登记派发目标，否则 queued 了没人领。"""
    modules = _modules_with_run_table()
    assert modules, "DDL 里一个 *_workflow_run 都没扫到，提取逻辑失效"
    missing = sorted(modules - set(RUN_DISPATCH_TASKS))
    assert not missing, f"模块有 workflow_run 表但没有派发目标：{missing}"


def test_scanner_catches_a_bypass(tmp_path: Path) -> None:
    """**变异验证**：造一个"本地仓储 + 无参实例化"的文件，扫描必须红。

    没有这一条，上面三个 scan 用例可能因为"扫到空集合"而永远绿。
    """
    bad = tmp_path / "bad_module.py"
    bad.write_text(
        "class WorkflowRunRepository:\n"
        "    async def start(self, session, **kw):\n"
        "        return 'run_x'\n"
        "\n"
        "def make():\n"
        "    return WorkflowRunRepository()\n",
        encoding="utf-8",
    )
    files = [bad]
    assert _classes_named(files, "WorkflowRunRepository") == [bad.name]
    assert _calls_named(files, "WorkflowRunRepository")[0][2] == 0


# ---------------------------------------------------------------------------
# 2. 真链路：start() 必须写 RunStateChanged
# ---------------------------------------------------------------------------


def _db_for(module: str) -> SqliteDB:
    return SqliteDB(
        (
            f"{module}_workflow_run",
            f"{module}_workflow_event",
            f"{module}_outbox_event",
        )
    )


@pytest.mark.parametrize("module", sorted(RUN_DISPATCH_TASKS))
async def test_start_writes_run_state_changed_outbox(module: str) -> None:
    """``start()`` → ``queued`` **并且**一条事件；两者同一事务。"""
    db = _db_for(module)
    try:
        runs = WorkflowRunRepository(module)
        out = await runs.start(
            _session_of(db),
            tenant_id=TID,
            run_type=f"{module}.probe",
            aggregate_type="probe",
            aggregate_id="a1",
            aggregate_revision=1,
            command_id=f"cmd-{module}",
            input_payload={"k": "v"},
            max_steps=5,
            max_tokens=1,
            max_cost=Decimal("0"),
            workspace_id=WS,
            library_id=LIB,
            business_node_id=LIB,
        )
        assert out["status"] == "queued", out

        run_row = db.fetch(f"{module}_workflow_run", run_id=out["run_id"])
        assert run_row is not None
        assert run_row["status"] == "queued"

        event = db.fetch(
            f"{module}_outbox_event",
            aggregate_type="workflow_run",
            aggregate_id=out["run_id"],
            event_type=RUN_STATE_CHANGED_EVENT,
        )
        assert event is not None, (
            f"{module}: start() 进了 queued 却没写 {RUN_STATE_CHANGED_EVENT}，"
            "这个 run 永远不会被 run_dispatch 领走"
        )
        task_name, owner, role, lane = RUN_DISPATCH_TASKS[module]
        assert event["destination"] == task_name
        assert event["status"] == "pending"
    finally:
        db.close()


def _session_of(db: SqliteDB) -> Any:
    """一次 ``AsyncSession`` 替身（共享同一内存库连接）。"""
    return SqliteSession(db.conn)
