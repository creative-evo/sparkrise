"""部署制品契约测试（compose / Dockerfile 与代码一致性）。

**不启动容器**——只静态解析文件，验证「文档要求的数字」与实际制品一致。

这类测试的价值：改代码（如 `role_registry` 的队列）时，若忘了同步 compose，
测试立刻失败。比人工比对可靠。
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]  # backend/
DEPLOY = ROOT.parent / "deploy"


class TestComposeApp:
    @pytest.fixture(scope="class")
    @classmethod
    def text(cls) -> str:
        p = DEPLOY / "compose.app.yml"
        assert p.is_file(), "compose.app.yml 不存在"
        return p.read_text(encoding="utf-8")

    def test_eight_services(self, text: str) -> None:
        """`24` §15.1：8 个应用服务。"""
        services = re.findall(r"^  (web|control|worker-[a-z-]+):$", text, re.M)
        assert len(services) == 8, f"实际 {len(services)}: {services}"

    def test_expected_service_names(self, text: str) -> None:
        expected = {
            "web",
            "control",
            "worker-interactive-coordinator",
            "worker-interactive-provider",
            "worker-batch-coordinator",
            "worker-batch-provider",
            "worker-media",
            "worker-integration",
        }
        actual = set(re.findall(r"^  (web|control|worker-[a-z-]+):$", text, re.M))
        assert actual == expected

    def test_six_workers_use_prefork_c1(self, text: str) -> None:
        """6 个 worker 必须 ``-P prefork -c 1``（不用 autoscale/threads）。"""
        assert text.count("- prefork") == 6
        # -c 后紧跟 "1"
        assert text.count("-c\n      - \"1\"") == 6

    def test_no_beat_no_flower_no_result_backend(self, text: str) -> None:
        """`24` §15：默认不启动 Beat / Flower / 结果后端。"""
        # 只在注释里提到这些词，不能出现在 command 里
        for banned in ("celery beat", "-B ", "flower", "--result-backend"):
            assert banned not in text, f"不应出现 {banned!r}"

    def test_web_pool_4_control_pool_2(self, text: str) -> None:
        """`24` §15.1：web 4、control 2。"""
        assert 'SPARKRISE_WORKLOAD: web' in text
        assert 'SPARKRISE_DB_POOL_SIZE: "4"' in text
        assert 'SPARKRISE_DB_POOL_SIZE: "2"' in text

    def test_workers_pool_2(self, text: str) -> None:
        """每个 worker 子进程池 2（共 6 个 worker → 6 处 "2"）。"""
        # web(4) 1 处 + control(2) 1 处 + 6 worker(2) 6 处 = 8 处
        assert text.count('SPARKRISE_DB_POOL_SIZE: "2"') == 7  # control + 6 worker

    def test_overflow_zero(self, text: str) -> None:
        """`24` §15.1：max_overflow=0，不借连接。"""
        assert 'SPARKRISE_DB_MAX_OVERFLOW: "0"' in text

    def test_web_only_binds_loopback(self, text: str) -> None:
        """部署 §4：禁止公网直连 web，只绑 127.0.0.1。"""
        assert '"127.0.0.1:8000:8000"' in text

    def test_secret_mounted_readonly(self, text: str) -> None:
        """部署 §12.3：Secret 只读挂载。"""
        assert text.count("read_only: true") >= 8  # 每个服务一处

    def test_no_latest_tag(self, text: str) -> None:
        """`43` §5：不用 latest。"""
        assert ":latest" not in text

    def test_queues_match_role_registry(self, text: str) -> None:
        """compose 里每个 worker 的队列必须与 role_registry 一致。"""
        from sparkrise.common.config.settings import Workload
        from sparkrise.runtime.role_registry import role_for

        mapping = {
            "worker-interactive-coordinator": Workload.WORKER_INTERACTIVE_COORDINATOR,
            "worker-interactive-provider": Workload.WORKER_INTERACTIVE_PROVIDER,
            "worker-batch-coordinator": Workload.WORKER_BATCH_COORDINATOR,
            "worker-batch-provider": Workload.WORKER_BATCH_PROVIDER,
            "worker-media": Workload.WORKER_MEDIA,
            "worker-integration": Workload.WORKER_INTEGRATION,
        }
        for svc_name, workload in mapping.items():
            role = role_for(workload)
            assert role is not None
            for q in role.queues:
                # compose 用 ${SPARKRISE_ENVIRONMENT:-dev} 占位代替环境名，
                # 因此把 dev 换回占位符再比对（这才是 compose 里真实写的字符串）
                expected = q.queue_name_for("dev").replace(
                    "sr.task.v1.dev.",
                    "sr.task.v1.${SPARKRISE_ENVIRONMENT:-dev}.",
                )
                assert expected in text, (
                    f"{svc_name} 缺队列 {q.queue_name_for('dev')}"
                )


class TestDockerfile:
    @pytest.fixture(scope="class")
    @classmethod
    def text(cls) -> str:
        p = ROOT / "Dockerfile"
        assert p.is_file(), "Dockerfile 不存在"
        return p.read_text(encoding="utf-8")

    def test_python_312(self, text: str) -> None:
        assert "python:3.12-slim-bookworm" in text

    def test_non_root_user(self, text: str) -> None:
        """部署 §12.3：不用容器 root 绕权限。"""
        assert "USER sparkrise" in text
        assert "useradd --uid 10001" in text

    def test_uv_frozen_install(self, text: str) -> None:
        """必须用 uv.lock 可复现安装，不能 `pip install` 裸装。"""
        assert "uv sync --frozen" in text

    def test_no_dev_dependencies_in_runtime(self, text: str) -> None:
        assert "--no-dev" in text

    def test_no_core_dump(self, text: str) -> None:
        """部署 §12.3：禁 core dump。"""
        assert "PYTHONFAULTHANDLER=0" in text

    def test_tini_as_init(self, text: str) -> None:
        """tini 做 PID 1，正确转发信号（Celery 优雅关闭依赖此）。"""
        assert "tini" in text
        assert 'ENTRYPOINT ["/usr/bin/tini", "--"]' in text

    def test_no_secrets_copied(self, text: str) -> None:
        """部署 §12.3：禁镜像 COPY 真实 Key/口令。"""
        assert ".env" not in text.replace(".env.example", "")
        assert "COPY . ." not in text
