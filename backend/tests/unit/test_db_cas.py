"""``common/db_cas.py`` 契约测试。

真实 MySQL 的 11 场景 20 项验证已在 WL-141 完成。

**为什么这个模块必须有严格测试**：它是所有仓储的并发安全基础。
如果它生成的 SQL 漏了 ``revision = :rev``，**所有模块的乐观锁同时失效**，
而且不会有任何报错——只是静默的并发覆盖。
"""

from __future__ import annotations

import inspect

import pytest

from sparkrise.common.contracts.errors import ConflictError, ValidationError
from sparkrise.common.db_cas import (
    CasSpec,
    cas_update,
    cas_update_with_run_version,
    lock_row,
    require_one,
    soft_delete,
    stale_guard,
)


class TestCasSpecInvariants:
    """**三条不变量**，每条都对应一次潜在事故。"""

    def test_always_increments_revision(self) -> None:
        """不变量 1：SET 必须含 ``revision = revision + 1``。

        漏了会导致：更新成功但 revision 不变，其他持有旧 revision 的
        请求会「看起来仍然有效」，造成重复更新。
        """
        sql, _ = CasSpec(table="t", scope={"a": 1}).build(expected_revision=1)
        assert "revision = revision + 1" in sql

    def test_always_filters_by_revision(self) -> None:
        """不变量 2：WHERE 必须含 ``revision = :__rev``。

        **漏了这一个就是灾难**：变成无条件更新，
        任何请求都能覆盖任何状态。
        """
        sql, params = CasSpec(table="t", scope={"a": 1}).build(expected_revision=7)
        assert "revision = :__rev" in sql
        assert params["__rev"] == 7

    def test_always_touches_updated_at(self) -> None:
        """不变量 3（默认）：SET 含 ``updated_at``。"""
        sql, params = CasSpec(table="t", scope={"a": 1}).build(expected_revision=1)
        assert "updated_at = :__now" in sql
        assert "__now" in params

    def test_can_skip_updated_at(self) -> None:
        sql, params = CasSpec(
            table="t", scope={"a": 1}, touch_updated_at=False
        ).build(expected_revision=1)
        assert "updated_at" not in sql
        assert "__now" not in params


class TestCasSpecValidation:
    def test_empty_scope_rejected(self) -> None:
        """**关键防护**：无 scope 等于全表更新，必须拒绝。"""
        with pytest.raises(ValidationError, match="禁止无条件更新"):
            CasSpec(table="t", scope={}).build(expected_revision=1)

    def test_empty_table_rejected(self) -> None:
        with pytest.raises(ValidationError, match="table 不能为空"):
            CasSpec(table="", scope={"a": 1}).build(expected_revision=1)

    def test_zero_revision_rejected(self) -> None:
        with pytest.raises(ValidationError, match="expected_revision"):
            CasSpec(table="t", scope={"a": 1}).build(expected_revision=0)

    def test_negative_revision_rejected(self) -> None:
        with pytest.raises(ValidationError, match="expected_revision"):
            CasSpec(table="t", scope={"a": 1}).build(expected_revision=-1)


class TestCasSpecSql:
    def test_scope_goes_to_where(self) -> None:
        sql, params = CasSpec(
            table="x", scope={"tenant_id": "t1", "id": "i1"}
        ).build(expected_revision=1)
        assert "tenant_id = :s_tenant_id" in sql
        assert "id = :s_id" in sql
        assert params["s_tenant_id"] == "t1"
        assert params["s_id"] == "i1"

    def test_assignments_go_to_set(self) -> None:
        sql, params = CasSpec(
            table="x", scope={"a": 1}, assignments={"status": "ok", "n": 5}
        ).build(expected_revision=1)
        # 参数名按序号（a0/a1）而非列名拼——列名可能是 MySQL 保留字
        # 或带反引号，拼进参数名会 1064。
        assert "status = :a0" in sql
        assert "n = :a1" in sql
        assert params["a0"] == "ok"
        assert params["a1"] == 5

    def test_reserved_word_column_quoted(self) -> None:
        """**``usage`` 是 MySQL 保留字**，列名带反引号时必须原样保留，
        且不能污染绑定参数名（曾经用 ``a_usage`` 导致 1064）。"""
        sql, params = CasSpec(
            table="ai_provider_call",
            scope={"call_id": "c1"},
            assignments={"`usage`": '{"t": 1}'},
        ).build(expected_revision=1)
        assert "`usage` = :a0" in sql
        assert params["a0"] == '{"t": 1}'
        # 参数名里绝不允许出现反引号
        assert all("`" not in k for k in params)

    def test_assignment_order_stable(self) -> None:
        """assignments 顺序决定 a0/a1 编号，必须与插入顺序一致。"""
        sql, params = CasSpec(
            table="x", scope={"a": 1},
            assignments={"first": 1, "second": 2, "third": 3},
        ).build(expected_revision=1)
        assert "first = :a0" in sql
        assert "second = :a1" in sql
        assert "third = :a2" in sql
        assert {k: v for k, v in params.items() if k.startswith("a")} == {
            "a0": 1, "a1": 2, "a2": 3,
        }

    def test_extra_where_appended(self) -> None:
        sql, _ = CasSpec(
            table="x", scope={"a": 1}, extra_where=["deleted_at IS NULL"]
        ).build(expected_revision=1)
        assert "deleted_at IS NULL" in sql

    def test_prefix_avoids_name_collision(self) -> None:
        """``s_`` / ``a_`` / ``__`` 前缀避免与列名冲突。"""
        sql, params = CasSpec(
            table="x", scope={"status": "s"}, assignments={"status": "a"}
        ).build(expected_revision=1)
        assert "s_status" in params and "a0" in params
        assert params["s_status"] == "s"
        assert params["a0"] == "a"


class TestStaleGuard:
    def test_default_field(self) -> None:
        assert stale_guard() == "last_run_version = :__rv"

    def test_custom_field(self) -> None:
        assert stale_guard(run_version_field="run_ver") == "run_ver = :__rv"

    def test_uses_double_underscore_param(self) -> None:
        """``__rv`` 前缀与 ``s_``/``a_`` 不冲突。"""
        assert stale_guard().endswith(":__rv")


class TestCasUpdate:
    """用假 session 验证 rowcount 校验逻辑。"""

    class _Result:
        def __init__(self, n: int | None) -> None:
            self.rowcount = n

    class _Session:
        def __init__(self, n: int | None) -> None:
            self.n = n
            self.sql: str | None = None
            self.params: dict | None = None

        async def execute(self, stmt, params=None):  # noqa: ANN001
            self.sql = str(stmt)
            self.params = params
            return TestCasUpdate._Result(self.n)

    async def test_rowcount_one_passes(self) -> None:
        s = self._Session(1)
        spec = CasSpec(table="t", scope={"a": 1}, assignments={"b": 2})
        await cas_update(s, spec, expected_revision=1)  # 不抛

    async def test_rowcount_zero_raises(self) -> None:
        s = self._Session(0)
        spec = CasSpec(table="t", scope={"a": 1})
        with pytest.raises(ConflictError):
            await cas_update(s, spec, expected_revision=1)

    async def test_rowcount_none_raises(self) -> None:
        s = self._Session(None)
        spec = CasSpec(table="t", scope={"a": 1})
        with pytest.raises(ConflictError):
            await cas_update(s, spec, expected_revision=1)

    async def test_rowcount_multi_raises(self) -> None:
        """**重要**：rowcount > 1 说明 scope 不够精确，也该报错。"""
        s = self._Session(3)
        spec = CasSpec(table="t", scope={"a": 1})
        with pytest.raises(ConflictError):
            await cas_update(s, spec, expected_revision=1)


class TestCasWithRunVersion:
    class _Result:
        def __init__(self, n: int) -> None:
            self.rowcount = n

    class _Session:
        def __init__(self, n: int) -> None:
            self.n = n
            self.sql: str | None = None
            self.params: dict | None = None

        async def execute(self, stmt, params=None):  # noqa: ANN001
            self.sql = str(stmt)
            self.params = params
            return TestCasWithRunVersion._Result(self.n)

    async def test_injects_guard_and_param(self) -> None:
        s = self._Session(1)
        spec = CasSpec(table="t", scope={"a": 1})
        await cas_update_with_run_version(
            s, spec, expected_revision=2, expected_run_version=5
        )
        assert s.sql is not None and "last_run_version = :__rv" in s.sql
        assert s.params is not None and s.params["__rv"] == 5

    async def test_mismatch_raises_with_stale_message(self) -> None:
        s = self._Session(0)
        spec = CasSpec(table="t", scope={"a": 1})
        with pytest.raises(ConflictError, match="陈旧"):
            await cas_update_with_run_version(
                s, spec, expected_revision=2, expected_run_version=5
            )

    async def test_does_not_mutate_caller_spec(self) -> None:
        """**不修改入参**：复用同一 spec 连续调用，条件只追加一次。"""
        spec = CasSpec(table="t", scope={"a": 1})
        s1 = self._Session(1)
        await cas_update_with_run_version(
            s1, spec, expected_revision=2, expected_run_version=5
        )
        assert spec.extra_where == []
        s2 = self._Session(1)
        await cas_update_with_run_version(
            s2, spec, expected_revision=2, expected_run_version=6
        )
        assert s2.sql is not None and s2.sql.count("last_run_version = :__rv") == 1
        # 原 spec 仍可被 cas_update 使用（不含 :__rv）
        s3 = self._Session(1)
        await cas_update(s3, spec, expected_revision=2)
        assert s3.sql is not None and ":__rv" not in s3.sql


class TestSoftDelete:
    class _Result:
        def __init__(self, n: int) -> None:
            self.rowcount = n

    class _Session:
        def __init__(self, n: int) -> None:
            self.n = n
            self.sql: str | None = None

        async def execute(self, stmt, params=None):  # noqa: ANN001
            self.sql = str(stmt)
            return TestSoftDelete._Result(self.n)

    async def test_sets_deleted_at(self) -> None:
        s = self._Session(1)
        await soft_delete(
            s, table="t", scope={"a": 1}, expected_revision=1
        )
        assert s.sql is not None
        assert "deleted_at = :__now" in s.sql

    async def test_requires_deleted_at_null(self) -> None:
        """**幂等保护**：已经删过的不该再删一次。"""
        s = self._Session(1)
        await soft_delete(
            s, table="t", scope={"a": 1}, expected_revision=1
        )
        assert s.sql is not None
        assert "deleted_at IS NULL" in s.sql

    async def test_can_include_status(self) -> None:
        s = self._Session(1)
        await soft_delete(
            s, table="t", scope={"a": 1}, expected_revision=1,
            status_field="status", deleted_status="archived",
        )
        assert s.sql is not None
        assert "status = :a0" in s.sql

    async def test_can_omit_status(self) -> None:
        s = self._Session(1)
        await soft_delete(
            s, table="t", scope={"a": 1}, expected_revision=1, status_field=None
        )
        assert s.sql is not None
        assert "status = :a0" not in s.sql

    async def test_rowcount_zero_raises(self) -> None:
        s = self._Session(0)
        with pytest.raises(ConflictError, match="已删除"):
            await soft_delete(
                s, table="t", scope={"a": 1}, expected_revision=1
            )


class TestDeletedAtAssignment:
    def test_deleted_at_without_updated_at(self) -> None:
        """``touch_updated_at=False`` 时 deleted_at 仍必须写（旧实现会静默丢失）。"""
        sql, params = CasSpec(
            table="t", scope={"a": 1}, touch_updated_at=False, touch_deleted_at=True
        ).build(expected_revision=1)
        assert "deleted_at = :__now" in sql
        assert "updated_at" not in sql
        assert "__now" in params

    def test_deleted_at_and_updated_at_share_now(self) -> None:
        sql, params = CasSpec(
            table="t", scope={"a": 1}, touch_deleted_at=True
        ).build(expected_revision=1)
        assert "deleted_at = :__now" in sql
        assert "updated_at = :__now" in sql
        assert sql.count(":__now") == 2

    def test_soft_delete_does_not_string_replace(self) -> None:
        src = inspect.getsource(soft_delete)
        assert ".replace(" not in src


class TestRequireOne:
    def test_one_passes(self) -> None:
        require_one(1, message="x")

    def test_zero_raises(self) -> None:
        with pytest.raises(ConflictError):
            require_one(0, message="x")

    def test_none_raises(self) -> None:
        with pytest.raises(ConflictError):
            require_one(None, message="x")

    def test_two_raises(self) -> None:
        with pytest.raises(ConflictError):
            require_one(2, message="x")


class TestLockRow:
    def test_empty_scope_rejected(self) -> None:
        import asyncio

        class S:
            async def execute(self, *a, **kw):  # noqa: ANN002, ANN003
                pass

        with pytest.raises(ValidationError, match="scope 不能为空"):
            asyncio.run(lock_row(S(), table="t", scope={}))

    def test_generates_for_update(self) -> None:
        """``FOR UPDATE`` 必须出现在 SQL 里，否则不是锁。"""
        src = inspect.getsource(lock_row)
        assert "FOR UPDATE" in src
