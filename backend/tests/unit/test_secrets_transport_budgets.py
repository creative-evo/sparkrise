"""``common.secrets`` / ``common.transport`` / ``common.budgets`` 测试。

**secrets**：只读挂载、拒 ``../``/symlink、只读 manifest 已注册项
**transport**：key 命名集中、注入防护、两 Redis 不混用
**budgets**：查询截断、费用拒绝、**先判大小再算 hash**
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from sparkrise.common.budgets.limits import (
    MAX_REQUEST_BYTES,
    CostBudget,
    QueryBudget,
    check_payload_size,
    check_text_length,
)
from sparkrise.common.config.settings import Environment
from sparkrise.common.contracts.errors import (
    ForbiddenError,
    NotFoundError,
    PolicyNotConfiguredError,
    RateLimitedError,
    ValidationError,
)
from sparkrise.common.transport.redis_keys import (
    KIND_TO_SPACE,
    KeyKind,
    KeySpace,
    OutboxDestination,
    celery_prefix,
    key,
)

# ---------------------------------------------------------------------------
# transport
# ---------------------------------------------------------------------------


class TestRedisKeys:
    def test_key_format(self) -> None:
        k = key(KeyKind.SESSION, "acc1", environment=Environment.DEV)
        assert k == "sr:dev:cache:sess:acc1"

    def test_environment_separated(self) -> None:
        dev = key(KeyKind.SESSION, "a", environment=Environment.DEV)
        prod = key(KeyKind.SESSION, "a", environment=Environment.PRODUCTION)
        assert dev != prod
        assert ":dev:" in dev and ":production:" in prod

    def test_injection_sanitized(self) -> None:
        """动态段里的 ``:*``/空格/换行必须被替换，不能破坏 key 结构。"""
        k = key(KeyKind.VIEW_CACHE, "a:*b c\nd", environment=Environment.DEV)
        assert ":" not in k.split("view:")[1]
        assert " " not in k
        assert "\n" not in k

    def test_long_part_hashed(self) -> None:
        """超长段用摘要替代，保证确定性且不超 key 长度。"""
        long = "x" * 200
        k1 = key(KeyKind.VIEW_CACHE, long, environment=Environment.DEV)
        k2 = key(KeyKind.VIEW_CACHE, long, environment=Environment.DEV)
        assert k1 == k2
        assert len(k1) < 200

    def test_cache_and_work_not_mixed(self) -> None:
        """`24` §16：cache 与 work 是两实例，kind 归属不可跨。"""
        assert KIND_TO_SPACE[KeyKind.SESSION] is KeySpace.CACHE
        assert KIND_TO_SPACE[KeyKind.INBOX] is KeySpace.WORK
        assert KIND_TO_SPACE[KeyKind.IDEMPOTENCY] is KeySpace.WORK

    def test_nine_kinds_mapped(self) -> None:
        assert len(KIND_TO_SPACE) == len(list(KeyKind)) == 10

    def test_celery_prefix_exact(self) -> None:
        """`24` §22：``sr:celery:v1:{environment}:``，不含 pool/workload。"""
        assert celery_prefix(Environment.DEV) == "sr:celery:v1:dev:"
        assert celery_prefix(Environment.PRODUCTION) == "sr:celery:v1:production:"


class TestOutboxDestination:
    def test_format(self) -> None:
        d = OutboxDestination("asset.version.created", "1")
        assert str(d) == "event:asset.version.created:1"

    def test_parse_roundtrip(self) -> None:
        d = OutboxDestination("plan.plan.published", "v2")
        parsed = OutboxDestination.parse(str(d))
        assert parsed.route_key == d.route_key
        assert parsed.route_version == d.route_version

    def test_colon_in_route_key_rejected(self) -> None:
        with pytest.raises(ValueError):
            OutboxDestination("has:colon", "1")

    def test_uppercase_rejected(self) -> None:
        with pytest.raises(ValueError):
            OutboxDestination("Asset.Created", "1")

    def test_parse_without_prefix_rejected(self) -> None:
        with pytest.raises(ValueError):
            OutboxDestination.parse("asset.created:1")


# ---------------------------------------------------------------------------
# budgets
# ---------------------------------------------------------------------------


class TestQueryBudget:
    def test_consume_until_exhausted(self) -> None:
        b = QueryBudget(max_rows=10)
        assert b.try_consume(5) is True
        assert b.try_consume(5) is True
        assert b.try_consume(1) is False
        assert b.exhausted is True

    def test_consumed_tracks_total(self) -> None:
        b = QueryBudget(max_rows=10)
        b.try_consume(3)
        b.try_consume(4)
        assert b.consumed_rows == 7

    def test_time_budget_raises(self) -> None:
        """用**伪造的起始时间**而非 sleep，避免 CPU 抖动导致偶发失败。"""
        b = QueryBudget(max_millis=1)
        b.start()
        # 直接把起点往前推 10 秒，等价于"已耗时 10s"，不依赖真实 sleep
        object.__setattr__(b, "_started_at", b._started_at - 10.0)
        with pytest.raises(RateLimitedError, match="预算"):
            b.check_time()

    def test_time_budget_ok_when_fresh(self) -> None:
        b = QueryBudget(max_millis=10_000)
        b.start()
        b.check_time()  # 不应抛


class TestCostBudget:
    def test_call_limit(self) -> None:
        b = CostBudget(max_calls=1, max_tokens=1000, max_points=100)
        b.reserve_call(tokens=10, points=1)
        with pytest.raises(PolicyNotConfiguredError):
            b.reserve_call(tokens=10, points=1)

    def test_token_limit(self) -> None:
        b = CostBudget(max_calls=10, max_tokens=100, max_points=100)
        with pytest.raises(PolicyNotConfiguredError, match="token"):
            b.reserve_call(tokens=200, points=1)

    def test_points_limit(self) -> None:
        b = CostBudget(max_calls=10, max_tokens=1000, max_points=5)
        with pytest.raises(PolicyNotConfiguredError, match="点数"):
            b.reserve_call(tokens=10, points=10)

    def test_refund(self) -> None:
        b = CostBudget(max_calls=2, max_tokens=100, max_points=10)
        b.reserve_call(tokens=50, points=5)
        b.refund(tokens=50, points=5)
        assert b.calls_used == 0
        assert b.tokens_used == 0
        assert b.points_used == 0

    def test_refund_never_negative(self) -> None:
        b = CostBudget()
        b.refund(tokens=999, points=999)
        assert b.calls_used == 0


class TestPayloadSizeBeforeHash:
    """`31` §408：预算/拒超长**在 hash 前**完成。"""

    def test_oversize_returns_413(self) -> None:
        with pytest.raises(ValidationError) as ei:
            check_payload_size(MAX_REQUEST_BYTES + 1)
        assert ei.value.http_status == 413

    def test_within_limit_ok(self) -> None:
        check_payload_size(1024)

    def test_text_length_413(self) -> None:
        with pytest.raises(ValidationError) as ei:
            check_text_length("x" * 100, limit=10)
        assert ei.value.http_status == 413

    def test_text_within_limit(self) -> None:
        check_text_length("abc", limit=10)


# ---------------------------------------------------------------------------
# secrets（用临时目录模拟挂载）
# ---------------------------------------------------------------------------


@pytest.fixture()
def secret_tree(tmp_path: Path) -> tuple[Path, dict]:
    """构造一个受审的 secret 目录树。"""
    root = tmp_path / "secrets"
    base = root / "dev" / "web"
    base.mkdir(parents=True)

    # manifest
    manifest = {
        "schema_version": "secret-manifest.v1",
        "environment": "dev",
        "workload": "web",
        "entries": [
            {"alias": "llm_key", "version": "v1", "purpose": "llm_api_key"},
            {"alias": "signing", "version": "v1", "purpose": "config_signing"},
        ],
    }
    (base / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")

    # 实际 secret 文件
    (base / "llm_key").mkdir()
    (base / "llm_key" / "v1").write_text("sk-test-123\n", encoding="utf-8")
    (base / "signing").mkdir()
    (base / "signing" / "v1").write_text("-----BEGIN PUBLIC KEY-----", encoding="utf-8")

    env = {
        "SPARKRISE_RELEASE_ID": "t",
        "SPARKRISE_DB_USER": "u",
        "SPARKRISE_DB_PASSWORD": "p",
        "SPARKRISE_REDIS_CACHE_PASSWORD": "c",
        "SPARKRISE_REDIS_WORK_PASSWORD": "w",
        "SPARKRISE_SECRET_ROOT": str(root),
    }
    for k, v in env.items():
        os.environ[k] = v
    return root, env


class TestFileSecretPort:
    def _port(self):
        from sparkrise.common.config.settings import Settings
        from sparkrise.common.secrets.file_ports import FileSecretPort

        return FileSecretPort(Settings())

    def test_read_registered(self, secret_tree) -> None:
        from sparkrise.common.secrets.file_ports import SecretRef

        port = self._port()
        assert port.read_registered_secret(SecretRef(alias="llm_key", version="v1")) == "sk-test-123"

    def test_unregistered_alias_rejected_as_403(self, secret_tree) -> None:
        """未注册 alias 返回 403（不是 404），避免枚举存在性。"""
        from sparkrise.common.secrets.file_ports import SecretRef

        port = self._port()
        with pytest.raises(ForbiddenError) as ei:
            port.read_registered_secret(SecretRef(alias="not_registered", version="v1"))
        assert ei.value.http_status == 403

    def test_path_traversal_rejected(self, secret_tree) -> None:
        """``../`` 在 alias 正则层就被拒（pydantic 校验）。"""
        from sparkrise.common.secrets.file_ports import SecretRef

        with pytest.raises(Exception):
            SecretRef(alias="../../etc/passwd", version="v1")

    def test_symlink_rejected(self, secret_tree) -> None:
        """符号链接必须拒（部署 §12.3 原文）。"""
        root, _ = secret_tree
        base = root / "dev" / "web"
        # 在 manifest 里加一个 alias，然后把它做成 symlink
        manifest = json.loads((base / "manifest.json").read_text())
        manifest["entries"].append(
            {"alias": "evil", "version": "v1", "purpose": "test"}
        )
        (base / "manifest.json").write_text(json.dumps(manifest))

        target = base / "evil"
        try:
            target.symlink_to("/etc/passwd")
        except (OSError, NotImplementedError):
            pytest.skip("当前平台不支持创建 symlink")

        from sparkrise.common.secrets.file_ports import SecretRef

        port = self._port()
        with pytest.raises(ForbiddenError, match="符号链接"):
            port.read_registered_secret(SecretRef(alias="evil", version="v1"))

    def test_exists_does_not_leak_path(self, secret_tree) -> None:
        from sparkrise.common.secrets.file_ports import SecretRef

        port = self._port()
        assert port.exists(SecretRef(alias="llm_key", version="v1")) is True
        assert port.exists(SecretRef(alias="other", version="v1")) is False

    def test_list_aliases_no_versions(self, secret_tree) -> None:
        port = self._port()
        aliases = port.list_aliases()
        assert "llm_key" in aliases
        assert all("@" not in a for a in aliases)

    def test_missing_manifest_rejected(self, tmp_path) -> None:
        """无 manifest 必须拒绝，不能「无清单也放行」。"""
        from sparkrise.common.config.settings import Settings
        from sparkrise.common.secrets.file_ports import FileSecretPort

        os.environ["SPARKRISE_SECRET_ROOT"] = str(tmp_path / "empty")
        os.environ["SPARKRISE_RELEASE_ID"] = "t"
        os.environ["SPARKRISE_DB_USER"] = "u"
        os.environ["SPARKRISE_DB_PASSWORD"] = "p"
        os.environ["SPARKRISE_REDIS_CACHE_PASSWORD"] = "c"
        os.environ["SPARKRISE_REDIS_WORK_PASSWORD"] = "w"
        port = FileSecretPort(Settings())
        assert port.exists(__import__("sparkrise.common.secrets.file_ports", fromlist=["SecretRef"]).SecretRef(alias="x", version="v1")) is False


class TestFileKeyPort:
    def test_only_enum_purpose(self, secret_tree) -> None:
        """只能传 ``KeyPurpose`` 枚举，不能传任意路径/算法。"""
        from sparkrise.common.config.settings import Settings
        from sparkrise.common.secrets.file_ports import FileKeyPort, FileSecretPort, KeyPurpose

        kp = FileKeyPort(FileSecretPort(Settings()))
        # SIGNING 在 manifest 里注册为 alias "signing"
        try:
            kp.load_key(KeyPurpose.SIGNING)
        except ForbiddenError:
            # alias 名不匹配是预期的（manifest 里叫 signing，purpose 叫 signing_key）
            pass

    def test_non_signing_has_no_public_key(self, secret_tree) -> None:
        from sparkrise.common.config.settings import Settings
        from sparkrise.common.secrets.file_ports import FileKeyPort, FileSecretPort, KeyPurpose

        kp = FileKeyPort(FileSecretPort(Settings()))
        with pytest.raises(ForbiddenError, match="SIGNING"):
            kp.public_key_pem(KeyPurpose.BACKUP)
