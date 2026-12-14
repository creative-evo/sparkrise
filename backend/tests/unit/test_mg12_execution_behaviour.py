"""`AdminOperationRepository.mark_executed` 的**真调用**测试。

## 上一版这里是假测试（这个教训必须留在文件里）

上一版写了 7 条「行为测试」，docstring 声称「真调 `request_execution`，
断言数据库里怎么变」。**但它既没 import `request_execution`，也没 import
`AdminOperationRepository`**——它是自己手抄了一段 ``UPDATE`` 打到 sqlite 上，
然后断言「我抄的这段 SQL 能改行」。

复审员用第三次变异验证揭穿了它：把**生产代码**
``billing_repositories.py`` 的 ``mark_executed`` 里 ``"executed_at": to_db_naive(now)``
改成 ``None``（这正是 MG-12 的原始缺陷），连跑 188 条相关测试——**全绿**。

**一个有约束力的测试，不可能在被测代码退化后仍然全绿。**

所以本文件的规则是：

> **必须 import 被测生产符号，并由测试变红来证明它坏了。**
> 写不出真调用，就老老实实叫「契约/形状断言」，不要叫行为测试。

（这类错误我在同一轮里犯了两次：上一轮是 C 项「注释说只读、实现却在写会话」，
这一轮是 E 项「注释说真调、实现却在抄 SQL」。**注释与实现不符**是同一个病。）

## 怎么在没 MySQL 的环境里真调

``mark_executed`` 内部只做两件事：构造 ``CasSpec``、调 ``cas_update``
（``common/db_cas.py:133``，只发一条 ``UPDATE ... WHERE ... AND revision = :rev``）。
这两步都能在 stdlib ``sqlite3`` 上跑——``_sqlite_session`` 从
``db/ddl-DB-0*.sql`` 转出真表结构，列名写错会直接 ``no such column``。

所以这里可以：**导入真的 `AdminOperationRepository`，真的调 `mark_executed`，
再读回那一行。**
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from sparkrise.common.contracts.errors import ConflictError
from sparkrise.modules.account.infrastructure.persistence.billing_repositories import (
    AdminOperationRepository,
)

from tests.unit._sqlite_session import SqliteDB

#: `account_admin_operation` 的 NOT NULL 列（真 DDL `db/ddl-DB-01.sql`）。
#:
#: 写成常量而不是散在各处：漏一列 sqlite 直接报 NOT NULL constraint failed，
#: 表结构与测试的耦合点只有这一处。注意租户列**叫 `target_tenant_id`**
#: 而不是 `tenant_id`——它表示「操作的目标租户」，平台级动作可为空。
_OP_NOT_NULL: dict[str, Any] = {
    "target_service": "account",
    "target_resource_type": "tenant",
    "requester_operator_id": "opr_1",
    "approval_required": 1,
    "request_body": "{}",
    "request_hash": b"0" * 32,
    "idempotency_key": "idem_1",
    "command_id": "cmd_1",
    "authentication_context": "{}",
    "expires_at": "2026-12-13T00:00:00",
    "created_at": "2026-12-12T00:00:00",
    "updated_at": "2026-12-12T00:00:00",
}


def _seed(db: SqliteDB, *, status: str, revision: int) -> None:
    db.seed(
        "account_admin_operation",
        operation_id="op1",
        action_key="tenant.create",
        target_tenant_id="t1",
        status=status,
        revision=revision,
        executed_at=None,
        error_code=None,
        result_summary=None,
        **_OP_NOT_NULL,
    )


def _run_mark_executed(
    db: SqliteDB,
    *,
    expected_revision: int,
    summary: dict[str, Any] | None = None,
    ok: bool = True,
    error_code: str | None = None,
) -> None:
    """真调生产 `AdminOperationRepository.mark_executed`（**不抄它的 SQL**）。"""

    async def _go() -> None:
        async with db.session_factory()() as session:
            await AdminOperationRepository().mark_executed(
                session,
                operation_id="op1",
                expected_revision=expected_revision,
                result_summary=summary,
                ok=ok,
                error_code=error_code,
            )
            await session.commit()

    asyncio.run(_go())


class TestMarkExecutedRealCall:
    """导入真仓储、真调 `mark_executed`、读回真行。"""

    def test_success_writes_status_timestamp_and_summary(self) -> None:
        db = SqliteDB(("account_admin_operation",))
        _seed(db, status="approved", revision=1)

        _run_mark_executed(
            db, expected_revision=1, summary={"tenant_id": "t1", "notes": []}
        )

        row = db.fetch("account_admin_operation", operation_id="op1")
        assert row is not None
        # 这三列是 MG-12 缺陷的核心：修之前恒为 NULL、状态永停 approved
        assert row["status"] == "executed"
        assert row["executed_at"] is not None, (
            "production mark_executed 没写 executed_at —— 这正是 MG-12 原缺陷"
        )
        assert row["result_summary"] is not None
        assert int(row["revision"]) == 2

    def test_failure_writes_failed_and_error_code(self) -> None:
        """`ok=False` 走 `failed` + `error_code`，同样要写 `executed_at`。"""
        db = SqliteDB(("account_admin_operation",))
        _seed(db, status="approved", revision=1)

        _run_mark_executed(db, expected_revision=1, ok=False, error_code="ASSET_DOWN")

        row = db.fetch("account_admin_operation", operation_id="op1")
        assert row is not None
        assert row["status"] == "failed"
        assert row["error_code"] == "ASSET_DOWN"
        assert row["executed_at"] is not None

    def test_cas_mismatch_raises_and_writes_nothing(self) -> None:
        """revision 不匹配 → `ConflictError`，行一字不改。"""
        db = SqliteDB(("account_admin_operation",))
        _seed(db, status="approved", revision=5)

        with pytest.raises(ConflictError):
            _run_mark_executed(db, expected_revision=1)

        row = db.fetch("account_admin_operation", operation_id="op1")
        assert row is not None
        assert row["status"] == "approved"
        assert row["executed_at"] is None
        assert int(row["revision"]) == 5

    def test_non_approved_status_raises(self) -> None:
        """`extra_where=["status = 'approved'"]`：`pending_approval` 不能直接执行。

        这是**没审批就执行**的防线，缺了它等于跳过双人审批。
        """
        db = SqliteDB(("account_admin_operation",))
        _seed(db, status="pending_approval", revision=1)

        with pytest.raises(ConflictError):
            _run_mark_executed(db, expected_revision=1)

        row = db.fetch("account_admin_operation", operation_id="op1")
        assert row is not None
        # 仍停在待审批，未被偷偷执行
        assert row["status"] == "pending_approval"
        assert row["executed_at"] is None


class TestMutationContract:
    """**变异验证的真实记录**（复审员做的那三次，对应本文件哪条守卫）。

    | 变异位置（生产代码） | 变异内容 | 本文件应否变红 | 对应测试 |
    | --- | --- | --- | --- |
    | `billing_repositories.py` `mark_executed` | `"executed_at": to_db_naive(now)` → `None` | **必须红** | `test_success_writes_*` / `test_failure_writes_*` |
    | 同上 | 去掉 `extra_where=["status = 'approved'"]` | **必须红** | `test_non_approved_status_raises` |
    | 同上 | `expected_revision` 不参与 CAS | **必须红** | `test_cas_mismatch_raises_*` |

    上一版正是栽在第一行：那时候把 `executed_at` 改成 `None`，本文件全绿。
    现在这些断言直接读**生产写入后的行**，所以同一次变异会红。
    """

    def test_guards_exist(self) -> None:
        """自检：确认上面三条真的都有对应断言（防止有人删掉其中一条）。"""
        import inspect

        src = inspect.getsource(TestMarkExecutedRealCall)
        assert "executed_at" in src, "缺少 executed_at 断言（变异 1 会失守）"
        assert "pending_approval" in src, "缺少非 approved 断言（变异 2 会失守）"
        assert "ConflictError" in src, "缺少 CAS 冲突断言（变异 3 会失守）"

    def test_real_repository_is_imported(self) -> None:
        """自检：文件必须真的 import 生产符号。

        这条看着傻，但它守的正是上一版的病：上一版**没有**这个 import，
        却声称是行为测试。有了这条，谁再把 import 删掉、退回手抄 SQL，
        这里会立刻红。
        """
        assert AdminOperationRepository is not None
        assert hasattr(AdminOperationRepository, "mark_executed")
