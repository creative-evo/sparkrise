"""``common/config`` 与 ``common/observability`` 测试。

依据：
- `24` §15.1 DB 池预算、`24` §22 ``global_keyprefix``
- `37` §13.1 ``log.v1`` 必填字段、禁入清单、4096 字节上限、队列丢弃
"""

from __future__ import annotations

import json
import logging
import os

import pytest

# ---------------------------------------------------------------------------
# 配置
# ---------------------------------------------------------------------------


@pytest.fixture()
def base_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """最小可用环境变量集合。"""
    env = {
        "SPARKRISE_RELEASE_ID": "test-release-1",
        "SPARKRISE_DB_USER": "sr_web",
        "SPARKRISE_DB_PASSWORD": "test-db-pwd",
        "SPARKRISE_REDIS_CACHE_PASSWORD": "test-cache-pwd",
        "SPARKRISE_REDIS_WORK_PASSWORD": "test-work-pwd",
    }
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    # 清掉可能从 shell 继承的其它 SPARKRISE_*，保证 extra=forbid 不误报
    for k in list(os.environ):
        if k.startswith("SPARKRISE_") and k not in env:
            monkeypatch.delenv(k, raising=False)


class TestSettings:
    def test_defaults(self, base_env: None) -> None:
        from sparkrise.common.config.settings import Settings

        s = Settings()
        assert s.environment.value == "dev"
        assert s.db_name == "sparkrise"
        assert s.db_pool_size == 4
        assert s.db_max_overflow == 0
        # 日志文件目录默认空 = 只写 stdout（`59` D-13：不采 stdout 需部署显式设 /app/logs）
        assert s.log_dir == ""

    def test_log_dir_can_be_set_for_file_logging(self, base_env: None) -> None:
        from sparkrise.common.config.settings import Settings

        s = Settings(log_dir="/app/logs")
        assert s.log_dir == "/app/logs"

    def test_keyprefix_auto_generated(self, base_env: None) -> None:
        """`24` §22：``sr:celery:v1:{environment}:``，不含 pool/workload。"""
        from sparkrise.common.config.settings import Settings

        s = Settings()
        assert s.celery_global_keyprefix == "sr:celery:v1:dev:"

    def test_keyprefix_mismatch_rejected(self, base_env: None, monkeypatch: pytest.MonkeyPatch) -> None:
        from sparkrise.common.config.settings import Settings

        monkeypatch.setenv("SPARKRISE_CELERY_GLOBAL_KEYPREFIX", "sr:celery:v1:dev:web:")
        with pytest.raises(Exception):
            Settings()

    def test_pool_exceeds_workload_budget_rejected(self, base_env: None, monkeypatch: pytest.MonkeyPatch) -> None:
        """`24` §15.1：web 池上限 4，调到 10 必须拒。"""
        from sparkrise.common.config.settings import Settings

        monkeypatch.setenv("SPARKRISE_DB_POOL_SIZE", "10")
        with pytest.raises(Exception, match="预算|超过"):
            Settings()

    def test_each_workload_has_budget(self) -> None:
        from sparkrise.common.config.settings import DB_POOL_BY_WORKLOAD, Workload

        assert len(DB_POOL_BY_WORKLOAD) == 8
        assert DB_POOL_BY_WORKLOAD[Workload.WEB] == 4
        assert DB_POOL_BY_WORKLOAD[Workload.CONTROL] == 2
        for w in Workload:
            if w is not Workload.WEB and w is not Workload.CONTROL:
                assert DB_POOL_BY_WORKLOAD[w] == 2

    def test_safe_summary_excludes_secrets(self, base_env: None) -> None:
        from sparkrise.common.config.settings import Settings

        s = Settings()
        summary = json.dumps(s.safe_summary())
        assert "test-db-pwd" not in summary
        assert "test-cache-pwd" not in summary
        assert "test-work-pwd" not in summary

    def test_db_url_uses_asyncmy(self, base_env: None) -> None:
        from sparkrise.common.config.settings import Settings

        assert Settings().db_url.startswith("mysql+asyncmy://")

    def test_db_url_carries_ssl_only_when_ca_configured(
        self, base_env: None, monkeypatch: pytest.MonkeyPatch, tmp_path
    ) -> None:
        """`settings.db_url` 必须带上 TLS 参数才匹配 REQUIRE SSL 账号（G07b）。"""
        from sparkrise.common.config.settings import Settings

        assert "ssl_ca" not in Settings().db_url  # 留空 = 不启用，不改既有行为
        ca = tmp_path / "mysql-ca.pem"
        ca.write_text("-----BEGIN CERTIFICATE-----\n", encoding="utf-8")
        monkeypatch.setenv("SPARKRISE_DB_SSL_CA_FILE", str(ca))
        url = Settings().db_url
        assert "&ssl_ca=" in url and "&ssl_check_hostname=true" in url

    def test_db_ssl_ca_missing_file_rejected(
        self, base_env: None, monkeypatch: pytest.MonkeyPatch, tmp_path
    ) -> None:
        """路径指向不存在的文件时启动期失败，不留到首个连接才炸。"""
        from sparkrise.common.config.settings import Settings

        monkeypatch.setenv("SPARKRISE_DB_SSL_CA_FILE", str(tmp_path / "gone.pem"))
        with pytest.raises(ValueError, match="db_ssl_ca_file"):
            Settings()

    def test_safe_summary_never_exposes_ca_path(
        self, base_env: None, monkeypatch: pytest.MonkeyPatch, tmp_path
    ) -> None:
        """CA 路径是 FILE 引用：不进 safe_summary/日志（§12.3 API 不返回路径）。"""
        from sparkrise.common.config.settings import Settings

        ca = tmp_path / "secretish-name.pem"
        ca.write_text("-----BEGIN CERTIFICATE-----\n", encoding="utf-8")
        monkeypatch.setenv("SPARKRISE_DB_SSL_CA_FILE", str(ca))
        assert "secretish-name" not in json.dumps(Settings().safe_summary())

    def test_broker_url_points_to_work(self, base_env: None) -> None:
        from sparkrise.common.config.settings import Settings

        assert ":6391" in Settings().celery_broker_url


# ---------------------------------------------------------------------------
# 日志
# ---------------------------------------------------------------------------


@pytest.fixture()
def settings_for_log(base_env: None):
    from sparkrise.common.config.settings import Settings

    return Settings()


class TestLogV1:
    def _format(self, settings, name: str = "app.test", level: int = logging.INFO) -> str:
        from sparkrise.common.observability.logging import LogV1Formatter

        rec = logging.LogRecord(name, level, __file__, 1, "m", None, None)
        rec.event_name = name
        return LogV1Formatter(settings).format(rec)

    def test_required_fields_present(self, settings_for_log) -> None:
        d = json.loads(self._format(settings_for_log))
        required = [
            "ts", "level", "environment", "release_id", "workload", "owner",
            "instance_id", "event_name", "trace_id", "span_id", "safe_code",
            "schema_version",
        ]
        for key in required:
            assert key in d, f"缺少必填字段 {key}"

    def test_schema_version(self, settings_for_log) -> None:
        assert json.loads(self._format(settings_for_log))["schema_version"] == "log.v1"

    def test_line_under_4096_bytes(self, settings_for_log) -> None:
        line = self._format(settings_for_log)
        assert len(line.encode("utf-8")) <= 4096

    def test_forbidden_password_dropped(self, settings_for_log) -> None:
        from sparkrise.common.observability.logging import LogV1Formatter

        rec = logging.LogRecord("app.t", logging.INFO, __file__, 1, "m", None, None)
        rec.event_name = "app.t"
        rec.password = "SUPER_SECRET"
        line = LogV1Formatter(settings_for_log).format(rec)
        assert "SUPER_SECRET" not in line

    def test_forbidden_body_dropped(self, settings_for_log) -> None:
        from sparkrise.common.observability.logging import LogV1Formatter

        rec = logging.LogRecord("app.t", logging.INFO, __file__, 1, "m", None, None)
        rec.event_name = "app.t"
        rec.body = "private chat content"
        line = LogV1Formatter(settings_for_log).format(rec)
        assert "private chat content" not in line

    def test_allowed_extra_kept(self, settings_for_log) -> None:
        from sparkrise.common.observability.logging import LogV1Formatter

        rec = logging.LogRecord("app.t", logging.INFO, __file__, 1, "m", None, None)
        rec.event_name = "app.t"
        rec.duration_ms = 42
        rec.http_status = 200
        d = json.loads(LogV1Formatter(settings_for_log).format(rec))
        assert d["duration_ms"] == 42
        assert d["http_status"] == 200

    def test_invalid_trace_becomes_null(self, settings_for_log) -> None:
        """非法 trace 置 null，不伪造。"""
        from sparkrise.common.observability.logging import LogV1Formatter, set_trace_context

        set_trace_context(trace_id="not-hex")
        rec = logging.LogRecord("app.t", logging.INFO, __file__, 1, "m", None, None)
        rec.event_name = "app.t"
        d = json.loads(LogV1Formatter(settings_for_log).format(rec))
        assert d["trace_id"] is None

    def test_oversize_line_dropped_not_truncated(self, settings_for_log) -> None:
        """`37` §13.1：超长**丢弃整行**，不截断后继续记。"""
        from sparkrise.common.observability.logging import LogV1Formatter

        rec = logging.LogRecord("app.t", logging.INFO, __file__, 1, "m", None, None)
        rec.event_name = "x" * 5000
        assert LogV1Formatter(settings_for_log).format(rec) == ""

    def test_log_extra_rejects_non_whitelisted(self) -> None:
        from sparkrise.common.observability.logging import log_extra

        with pytest.raises(ValueError):
            log_extra(password="x")

    def test_log_extra_accepts_whitelisted(self) -> None:
        from sparkrise.common.observability.logging import log_extra

        assert log_extra(error_type="timeout") == {"error_type": "timeout"}
