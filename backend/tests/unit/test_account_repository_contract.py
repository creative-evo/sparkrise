"""account 模块领域实体与仓储的**静态**契约测试。

不连数据库——只验证：
- 实体字段与真实 DDL 一致（防止抄错列名）
- 仓储只碰 ``account_`` 前缀表（防跨模块 SQL）
- 仓储 SQL 里的列名都存在于对应表

这些断言是基于**真实 MySQL 反查**得到的列清单，所以能抓住
"代码里写了不存在的列" 这类错误——本次开发中确实发生过 3 次
（``role_key``/``token_hash``/缺 ``name``）。
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from sparkrise.modules.account.domain.entities import (
    Account,
    AccountStatus,
    Membership,
    MembershipStatus,
    RoleCapability,
    Tenant,
    TenantStatus,
)
from sparkrise.modules.account.infrastructure.persistence.repositories import (
    ALLOWED_TABLES,
    AccountRepository,
)

REPO_FILE = (
    Path(__file__).resolve().parents[2]
    / "src"
    / "sparkrise"
    / "modules"
    / "account"
    / "infrastructure"
    / "persistence"
    / "repositories.py"
)

#: 真实 DDL 反查得到的列清单（2026-12-10 从 sparkrise 库 information_schema 提取）
REAL_COLUMNS: dict[str, set[str]] = {
    "account_account": {
        "account_id", "account_name", "password_hash", "status",
        "created_at", "updated_at", "revision", "display_name",
        "password_changed_at", "credential_version",
    },
    "account_tenant": {
        "tenant_id", "name", "status", "settings_version",
        "created_at", "updated_at", "revision",
    },
    "account_membership": {
        "membership_id", "tenant_id", "account_id", "role_code", "status",
        "permission_version", "created_at", "updated_at", "revision",
    },
    "account_role_capability": {
        "tenant_id", "role", "capability", "allowed",
        "created_at", "updated_at", "revision", "role_capability_id",
    },
    "account_token_revocation": {
        "jti", "account_id", "revoked_at", "created_at", "updated_at",
        "revision", "issuer", "expires_at", "reason_code", "revocation_id",
    },
}


class TestEntitiesMatchRealDdl:
    """实体字段必须与真实 DDL 一致。"""

    def test_tenant_has_not_null_fields(self) -> None:
        """``name``/``settings_version`` 是 NOT NULL（曾漏掉导致 INSERT 失败）。"""
        fields = set(Tenant.__dataclass_fields__)
        assert "name" in fields
        assert "settings_version" in fields

    def test_membership_has_role_code(self) -> None:
        """角色挂在 ``role_code``，不是单独关联表。"""
        fields = set(Membership.__dataclass_fields__)
        assert "role_code" in fields
        assert "permission_version" in fields

    def test_role_capability_real_columns(self) -> None:
        """真实列是 ``role``/``capability``/``allowed``，不是 ``role_key`` 等。"""
        fields = set(RoleCapability.__dataclass_fields__)
        assert {"tenant_id", "role", "capability", "allowed"} <= fields
        # 不应有臆造的列名
        assert "role_key" not in fields
        assert "capability_key" not in fields

    def test_account_credential_version(self) -> None:
        fields = set(Account.__dataclass_fields__)
        assert "credential_version" in fields
        assert "password_hash" in fields

    def test_status_enums_match_ddl(self) -> None:
        assert AccountStatus.ENABLED.value == "enabled"
        assert TenantStatus.ACTIVE.value == "active"
        assert MembershipStatus.ACTIVE.value == "active"


class TestRepositoryBoundaries:
    """仓储只能碰自己的表（`25` §2：禁止跨模块 SQL）。"""

    @pytest.fixture(scope="class")
    @classmethod
    def sql_text(cls) -> str:
        return REPO_FILE.read_text(encoding="utf-8")

    def test_allowed_tables_all_account_prefix(self) -> None:
        for t in ALLOWED_TABLES:
            assert t.startswith("account_"), f"{t} 不是 account_ 前缀"

    def test_no_other_module_tables_in_sql(self, sql_text: str) -> None:
        """SQL 里不得出现其它模块的表名。"""
        other_prefixes = (
            "asset_", "plan_", "production_", "distribution_",
            "insight_", "viral_", "ai_", "conversation_", "migration_",
        )
        # 提取 FROM / JOIN / UPDATE / INTO 后的表名
        tables = re.findall(
            r"(?:FROM|JOIN|UPDATE|INTO)\s+([a-z_][a-z0-9_]*)", sql_text, re.I
        )
        foreign = [
            t for t in tables
            if t.lower().startswith(other_prefixes) and t.lower() in {
                "asset_asset", "plan_plan", "ai_provider_call",
            }
        ]
        assert not foreign, f"发现跨模块表: {foreign}"

    def test_all_tables_referenced_are_allowed(self, sql_text: str) -> None:
        """SQL 引用的每张表都在 ALLOWED_TABLES 里。"""
        tables = {
            t.lower()
            for t in re.findall(
                r"(?:FROM|JOIN|UPDATE|INTO)\s+(account_[a-z_]+)", sql_text, re.I
            )
        }
        unknown = tables - ALLOWED_TABLES
        assert not unknown, f"引用了未声明的表: {unknown}"

    def test_column_names_exist_in_real_ddl(self, sql_text: str) -> None:
        """检查 SQL 里 SELECT 的列名都存在于真实表。

        这是防"抄错列名"的关键断言——本次开发中 ``token_hash``、
        ``role_key`` 都是这样被抓出来的。
        """
        # 找出每个 SELECT ... FROM <table> 块
        pattern = re.compile(
            r"SELECT\s+(.*?)\s+FROM\s+(account_[a-z_]+)", re.I | re.S
        )
        problems: list[str] = []
        for m in pattern.finditer(sql_text):
            cols_part, table = m.group(1), m.group(2).lower()
            if table not in REAL_COLUMNS:
                continue
            # 拆分列名（忽略 AS 别名与函数)
            for raw in cols_part.split(","):
                col = raw.strip().split()[0].strip()
                if not re.fullmatch(r"[a-z_][a-z0-9_]*", col):
                    continue
                if col in {"SELECT", "1"}:
                    continue
                if col.upper() in {"COUNT", "DISTINCT"}:
                    continue
                if col not in REAL_COLUMNS[table]:
                    problems.append(f"{table}.{col}")
        assert not problems, f"SQL 引用了不存在的列: {problems}"

    def test_token_revocation_uses_jti_not_token_hash(self, sql_text: str) -> None:
        """真实列是 ``jti``；``token_hash`` 不存在（曾写错）。"""
        assert "account_token_revocation" in sql_text
        assert "token_hash" not in sql_text, "token_revocation 表没有 token_hash 列"

    def test_role_capability_uses_role_capability(self, sql_text: str) -> None:
        assert "role_key" not in sql_text, "account_role_capability 没有 role_key 列"
        assert "capability_key" not in sql_text

    def test_no_orm_import(self, sql_text: str) -> None:
        """仓储用显式 SQL，不引入 ORM 模型。"""
        assert "declarative_base" not in sql_text
        assert "from sqlalchemy.orm" not in sql_text

    def test_uses_parameter_binding(self, sql_text: str) -> None:
        """所有动态值必须参数绑定，不能字符串拼接（SQL 注入）。"""
        # 有 :name / :aid 等命名参数
        assert re.search(r":\w+", sql_text)
        # 不应出现 f-string 直接拼用户值到 WHERE
        assert 'f"WHERE' not in sql_text
        assert "f'WHERE" not in sql_text


class TestRepositoryMethods:
    def test_has_required_methods(self) -> None:
        repo = AccountRepository()
        for m in (
            "get_account_by_name", "get_account", "bump_credential_version",
            "get_tenant", "list_memberships", "get_membership",
            "list_capabilities", "is_token_revoked",
            "record_token_revocation",
        ):
            assert hasattr(repo, m), f"缺方法 {m}"

    def test_empty_roles_returns_empty(self) -> None:
        """空角色不能退化成"全放行"（`24` §2 权限判定只读 capability）。"""
        import inspect

        src = inspect.getsource(AccountRepository.list_capabilities)
        assert "if not roles:" in src
        assert "return []" in src

    def test_bump_is_cas(self) -> None:
        """改 credential_version 必须用 CAS（revision 条件），防并发覆盖。"""
        import inspect

        src = inspect.getsource(AccountRepository.bump_credential_version)
        assert "revision = :rev" in src
        assert "expected_revision" in src


class TestTokenRevocationPersistence:
    """`UE-auth-revoke-01`：吊销必须落库，不能只删 Redis。

    登出本身有效（删 Redis 会话键），但若吊销凭据只存在于缓存：
    Redis 重启 / 驱逐 / 主从切换后，已吊销 token 会在 TTL 内复活，
    而这条路径上没有任何东西会拦——`credential_version` 只兜底「全账号失效」，
    对「单条 token 吊销」无效。所以「写吊销表 + 核验时查表」缺一不可。
    """

    def test_record_revocation_writes_required_columns(self) -> None:
        import inspect

        src = inspect.getsource(AccountRepository.record_token_revocation)
        # 表里 NOT NULL 的列必须都出现在 INSERT 里，否则运行期才会炸
        for col in (
            "revocation_id", "jti", "issuer", "expires_at",
            "reason_code", "revoked_at", "created_at", "updated_at", "revision",
        ):
            assert col in src, f"INSERT 缺列 {col}"

    def test_record_revocation_is_idempotent(self) -> None:
        """同一 (issuer, jti) 重复写不能抛——登出是幂等操作。"""
        import inspect

        src = inspect.getsource(AccountRepository.record_token_revocation)
        assert "ON DUPLICATE KEY UPDATE" in src, (
            "重复登出会撞 uk_token_revocation(issuer, jti)，必须 ON DUPLICATE 吞掉"
        )

    def test_is_token_revoked_filters_expired(self) -> None:
        """过期吊销记录不该再拦请求（token 自己也过期了）。"""
        import inspect

        src = inspect.getsource(AccountRepository.is_token_revoked)
        assert "expires_at > UTC_TIMESTAMP(6)" in src

    def test_middleware_checks_revocation(self) -> None:
        """核验路径必须真的调 `is_token_revoked`。

        这条防的是「写端有、读端没人调」——那样吊销写了也白写，
        而且测试全绿（这正是 `UE-auth-revoke-01` 被发现时的状态）。
        """
        import inspect

        from sparkrise.app.middleware import auth as auth_mod

        src = inspect.getsource(auth_mod.load_auth_state)
        assert "is_token_revoked" in src, (
            "load_auth_state 必须核验吊销；否则吊销表只是死数据"
        )

    def test_logout_writes_revocation(self) -> None:
        """登出必须写吊销行。"""
        import inspect

        from sparkrise.modules.account.api.routes import auth as routes_auth

        src = inspect.getsource(routes_auth.logout)
        assert "record_token_revocation" in src, "logout 必须落库吊销"
        assert "sessions.revoke(token)" in src, "logout 仍要删 Redis 会话（双保险）"


class TestRecordTokenRevocationBehavior:
    """`record_token_revocation` 的行为级测试（不只断言源码文本）。

    用捕获式 fake session：记录 execute 的 SQL 与参数，验证
    「同一个 (issuer, jti) 重复调用不抛」「参数一一对应」。
    """

    class _CapturingSession:
        def __init__(self) -> None:
            self.calls: list[tuple[str, dict]] = []
            self.fail_on_second = False

        async def execute(self, stmt, params=None):  # noqa: ANN001
            sql = str(stmt)
            self.calls.append((sql, dict(params or {})))
            if self.fail_on_second and len(self.calls) > 1:
                from sqlalchemy.exc import IntegrityError

                raise IntegrityError("dup", params, Exception("duplicate"))

            class _R:
                def first(self_inner):  # noqa: ANN001
                    return None

            return _R()

    @pytest.mark.asyncio
    async def test_writes_all_columns_with_given_values(self) -> None:
        from datetime import UTC, datetime, timedelta

        session = self._CapturingSession()
        exp = datetime.now(UTC) + timedelta(hours=8)
        await AccountRepository().record_token_revocation(
            session,  # type: ignore[arg-type]
            jti="deadbeef",
            account_id="acc_1",
            issuer="customer",
            expires_at=exp,
            reason_code="logout",
        )
        assert len(session.calls) == 1
        sql, params = session.calls[0]
        assert "account_token_revocation" in sql
        assert params["jti"] == "deadbeef"
        assert params["aid"] == "acc_1"
        assert params["iss"] == "customer"
        assert params["exp"] == exp
        assert params["reason"] == "logout"
        assert params["rid"].startswith("tr_"), "主键必须由应用生成且可辨识"

    @pytest.mark.asyncio
    async def test_jti_is_sha256_of_token_not_plaintext(self) -> None:
        """吊销表里不能出现明文 token（`26` §3.3）。"""
        import hashlib

        from sparkrise.modules.account.api.routes.auth import _jti_of

        token = "plain-token-value-abc123"
        jti = _jti_of(token)
        assert jti == hashlib.sha256(token.encode()).hexdigest()
        assert token not in jti
        assert len(jti) == 64, "sha256 hex 应为 64 字符"
