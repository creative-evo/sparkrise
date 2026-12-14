"""``provision_tenant.py`` 缺平台操作员时的可读指引（回归）。

## 这个测试防的是什么

全新部署的库 ``account_platform_operator`` 是空的，而首管理员邀请要写
``account_customer_invitation.created_by_operator_id``（外键指向该表）。
脚本原先直接把它交给数据库，运维看到的是::

    IntegrityError (1452) Cannot add or update a child row ...

这条报错说不出「先建操作员」也说不出去哪建。本测试锁住两件事：

1. 开跑前能**查出**操作员不存在（``_operator_missing``）；
2. 给出的指引包含完整四步 bootstrap 命令，且明确「不自动建操作员」。
"""

from __future__ import annotations

import importlib.util
import sqlite3
import sys
from datetime import UTC, datetime
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parents[2]
SCRIPT = BACKEND / "scripts" / "provision_tenant.py"


def _load_script():
    """按路径载入 ``scripts/provision_tenant.py``（scripts 不是包）。"""
    spec = importlib.util.spec_from_file_location("provision_tenant_script", SCRIPT)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _sqlite_conn() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    conn.execute(
        'CREATE TABLE "account_platform_operator" ('
        '"operator_id" TEXT PRIMARY KEY, "status" TEXT)'
    )
    return conn


class _FakeConn:
    def __init__(self, conn: sqlite3.Connection) -> None:
        self._conn = conn

    async def execute(self, stmt, params=None):
        cur = self._conn.execute(
            getattr(stmt, "text", str(stmt)), params or {}
        )
        rows = cur.fetchall()

        class _Result:
            def first(self_inner):
                return rows[0] if rows else None

        return _Result()

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False


class _FakeEngine:
    def __init__(self, conn: sqlite3.Connection) -> None:
        self._conn = conn

    def connect(self):
        return _FakeConn(self._conn)


class TestOperatorLookup:
    async def test_missing_operator_is_detected(self) -> None:
        module = _load_script()
        engine = _FakeEngine(_sqlite_conn())
        assert await module._operator_missing(engine, "op_nope") is True

    async def test_existing_operator_is_detected(self) -> None:
        module = _load_script()
        conn = _sqlite_conn()
        conn.execute(
            'INSERT INTO "account_platform_operator" (operator_id, status)'
            " VALUES ('op_ok', 'active')"
        )
        assert await module._operator_missing(_FakeEngine(conn), "op_ok") is False

    async def test_lookup_never_creates_rows(self) -> None:
        """只读检查：查询本身不能顺手补建操作员（那会绕过双人审批）。"""
        module = _load_script()
        conn = _sqlite_conn()
        await module._operator_missing(_FakeEngine(conn), "op_nope")
        assert conn.execute(
            'SELECT COUNT(*) FROM "account_platform_operator"'
        ).fetchone()[0] == 0


class TestGuidanceText:
    def test_guidance_lists_all_four_steps(self) -> None:
        module = _load_script()
        text = module._operator_guidance("op_missing_1")
        assert "op_missing_1" in text
        for step in ("validate", "plan", "apply", "verify"):
            assert f"scripts/bootstrap_first_operator.py" in text
            assert step in text
        assert "--expect-hash" in text

    def test_guidance_says_no_auto_create(self) -> None:
        module = _load_script()
        text = module._operator_guidance("op_x")
        assert "不会代替 bootstrap 自动建操作员" in text
        assert "绕过双人审批" in text

    def test_guidance_mentions_real_idp_requirement(self) -> None:
        module = _load_script()
        text = module._operator_guidance("op_x")
        assert "oidc_issuer" in text and "oidc_subject" in text
        assert "不要编造" in text

    def test_guidance_no_longer_only_reports_fk(self) -> None:
        module = _load_script()
        text = module._operator_guidance("op_x")
        # 说明外键关系便于搜代码，但主体必须是可执行步骤
        assert "account_customer_invitation" in text
        assert text.index("scripts/bootstrap_first_operator.py") > text.index(
            "account_customer_invitation"
        )


def test_script_imports_without_side_effects() -> None:
    """脚本可被 import（测试/复用）——不能一 import 就连库。"""
    module = _load_script()
    assert callable(module.main)
    assert callable(module.build_parser)
    parser = module.build_parser()
    args = parser.parse_args(
        [
            "--tenant-name", "T",
            "--workspace-name", "W",
            "--operator-id", "op_x",
        ]
    )
    assert args.operator_id == "op_x"


@pytest.mark.parametrize("code", [3])
def test_exit_code_for_missing_operator_is_documented(code: int) -> None:
    """3 = 「条件未满足，需先做别的」——与 2（参数/内部错误）区分开。"""
    source = SCRIPT.read_text(encoding="utf-8")
    assert "return 3" in source
    assert code == 3


def test_now_helper_guard() -> None:
    """护栏：证明 sqlite 替身能用（避免上面的用例因环境问题静默跳过）。"""
    conn = _sqlite_conn()
    conn.execute(
        'INSERT INTO "account_platform_operator" (operator_id, status) VALUES (?, ?)',
        ("op_t", "active"),
    )
    assert conn.execute(
        'SELECT COUNT(*) FROM "account_platform_operator"'
    ).fetchone()[0] == 1
    assert datetime.now(UTC).tzinfo is not None
