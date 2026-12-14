"""``runtime.celery_app`` 队列注册表测试。

核心断言：13 个队列**逐条**匹配 `24` §15.2 原文，且 workload 分配正确。

这是可靠性层的地基——队列名错一个字符，任务就会永远不被消费。
"""

from __future__ import annotations

import pytest

from sparkrise.common.config.settings import Workload

#: `24` §15.2 全表（环境 dev），**逐字**抄录
EXPECTED_QUEUES = [
    "sr.task.v1.dev.asset.parse.media",
    "sr.task.v1.dev.asset.index.batch",
    "sr.task.v1.dev.plan.plan.batch",
    "sr.task.v1.dev.production.generation.batch",
    "sr.task.v1.dev.production.render.media",
    "sr.task.v1.dev.distribution.publish.integration",
    "sr.task.v1.dev.insight.sync.integration",
    "sr.task.v1.dev.insight.import.media",
    "sr.task.v1.dev.insight.report.batch",
    "sr.task.v1.dev.viral.viral.batch",
    "sr.task.v1.dev.conversation.turn.interactive",
    "sr.task.v1.dev.ai.provider.interactive",
    "sr.task.v1.dev.ai.provider.batch",
]

#: 每个 workload 应消费的队列数（`24` §15.1 的「队列职责」列）
EXPECTED_COUNT_BY_WORKLOAD = {
    Workload.WEB: 0,
    Workload.CONTROL: 0,
    Workload.WORKER_INTERACTIVE_COORDINATOR: 1,
    Workload.WORKER_INTERACTIVE_PROVIDER: 1,
    Workload.WORKER_BATCH_COORDINATOR: 5,
    Workload.WORKER_BATCH_PROVIDER: 1,
    Workload.WORKER_MEDIA: 3,
    Workload.WORKER_INTEGRATION: 2,
}


@pytest.fixture(autouse=True)
def local_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    # Import-time Celery construction needs validated settings, not real services.
    for key, value in {
        "RELEASE_ID": "unit-58",
        "DB_USER": "unit-only",
        "DB_PASSWORD": "synthetic",
        "REDIS_CACHE_PASSWORD": "synthetic",
        "REDIS_WORK_PASSWORD": "synthetic",
    }.items():
        monkeypatch.setenv("SPARKRISE_" + key, value)


class TestQueueRegistry:
    def test_compose_actual_cli_queues(self) -> None:
        """Celery splits on comma without trimming; folded YAML once broke 7 names."""
        from pathlib import Path

        import yaml
        from celery.utils.text import str_to_list

        from sparkrise.runtime.celery_app import queues_for_workload

        compose = yaml.safe_load(
            (Path(__file__).resolve().parents[3] / "deploy/compose.app.yml").read_text(encoding="utf-8")
        )
        all_names = []
        for role, value in compose["services"].items():
            if not role.startswith("worker-"):
                continue
            args = value["command"]
            actual = str_to_list(args[args.index("-Q") + 1].replace("${SPARKRISE_ENVIRONMENT:-dev}", "dev"))
            assert actual == queues_for_workload(Workload(role), "dev")
            assert all(q == q.strip() for q in actual)
            all_names.extend(actual)
        assert sorted(all_names) == sorted(EXPECTED_QUEUES)

    def test_exactly_thirteen(self) -> None:
        from sparkrise.runtime.celery_app import QUEUE_REGISTRY

        assert len(QUEUE_REGISTRY) == 13

    def test_queue_names_match_doc(self) -> None:
        from sparkrise.runtime.celery_app import QUEUE_REGISTRY

        actual = [q.queue_name_for("dev") for q in QUEUE_REGISTRY]
        assert actual == EXPECTED_QUEUES

    def test_task_names_unique(self) -> None:
        """``ai.provider`` 出现两次，必须靠 lane 区分不撞名。"""
        from sparkrise.runtime.celery_app import QUEUE_REGISTRY

        names = [q.task_name() for q in QUEUE_REGISTRY]
        assert len(names) == len(set(names)) == 13

    @pytest.mark.parametrize(("workload", "count"), EXPECTED_COUNT_BY_WORKLOAD.items())
    def test_queues_per_workload(self, workload: Workload, count: int) -> None:
        from sparkrise.runtime.celery_app import queues_for_workload

        assert len(queues_for_workload(workload, "dev")) == count

    def test_total_equals_thirteen(self) -> None:
        """所有 workload 的队列数之和 = 13（无遗漏、无重复分配）。"""
        from sparkrise.runtime.celery_app import queues_for_workload

        total = sum(len(queues_for_workload(w, "dev")) for w in Workload)
        assert total == 13

    def test_environment_substitution(self) -> None:
        from sparkrise.runtime.celery_app import queues_for_workload

        prod = queues_for_workload(Workload.WORKER_MEDIA, "production")
        assert all(q.startswith("sr.task.v1.production.") for q in prod)


class TestTaskRoutes:
    def test_route_count(self, monkeypatch: pytest.MonkeyPatch) -> None:
        for k, v in {
            "SPARKRISE_RELEASE_ID": "t",
            "SPARKRISE_DB_USER": "u",
            "SPARKRISE_DB_PASSWORD": "p",
            "SPARKRISE_REDIS_CACHE_PASSWORD": "c",
            "SPARKRISE_REDIS_WORK_PASSWORD": "w",
        }.items():
            monkeypatch.setenv(k, v)
        from sparkrise.common.config.settings import Settings
        from sparkrise.runtime.celery_app import EXTRA_TASK_SPECS, task_routes

        routes = task_routes(Settings())
        # 13 个队列任务 + 非队列任务（ai.call.finished 与 7 个 sr.run.dispatch.*，
        # 见 EXTRA_TASK_SPECS）。**队列仍是 13 个**，多出来的只是任务名。
        assert len(routes) == 13 + len(EXTRA_TASK_SPECS)

    def test_route_queue_exists(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """每条路由指向的队列必须存在于注册表（防拼写错误）。"""
        for k, v in {
            "SPARKRISE_RELEASE_ID": "t",
            "SPARKRISE_DB_USER": "u",
            "SPARKRISE_DB_PASSWORD": "p",
            "SPARKRISE_REDIS_CACHE_PASSWORD": "c",
            "SPARKRISE_REDIS_WORK_PASSWORD": "w",
        }.items():
            monkeypatch.setenv(k, v)
        from sparkrise.common.config.settings import Settings
        from sparkrise.runtime.celery_app import task_routes

        routes = task_routes(Settings())
        for task, target in routes.items():
            assert target["queue"] in EXPECTED_QUEUES, f"{task} → {target['queue']} 不在注册表"


class TestCeleryConfig:
    def test_acks_late(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """`24` §16.2：显式 ACK，子进程被杀时消息回队列。"""
        for k, v in {
            "SPARKRISE_RELEASE_ID": "t",
            "SPARKRISE_DB_USER": "u",
            "SPARKRISE_DB_PASSWORD": "p",
            "SPARKRISE_REDIS_CACHE_PASSWORD": "c",
            "SPARKRISE_REDIS_WORK_PASSWORD": "w",
        }.items():
            monkeypatch.setenv(k, v)
        from sparkrise.runtime.celery_app import create_celery

        app = create_celery()
        assert app.conf.task_acks_late is True
        assert app.conf.worker_prefetch_multiplier == 1
        assert app.conf.task_ignore_result is True  # 无结果后端
        assert app.conf.broker_transport_options["global_keyprefix"] == "sr:celery:v1:dev:"

    def test_json_only_serialization(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """禁止 pickle（安全）。"""
        for k, v in {
            "SPARKRISE_RELEASE_ID": "t",
            "SPARKRISE_DB_USER": "u",
            "SPARKRISE_DB_PASSWORD": "p",
            "SPARKRISE_REDIS_CACHE_PASSWORD": "c",
            "SPARKRISE_REDIS_WORK_PASSWORD": "w",
        }.items():
            monkeypatch.setenv(k, v)
        from sparkrise.runtime.celery_app import create_celery

        app = create_celery()
        assert app.conf.accept_content == ["json"]
        assert app.conf.task_serializer == "json"

    def test_fixed_config_table_16_2(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """`24` §16.2 固定配置表：逐项断言，**不靠 Celery 默认值**。

        这些开关错了不会抛异常，只会让「毒消息无限 requeue」「任务被重复
        投递」「远控面暴露」这类事故在很久以后才暴露。
        """
        for k, v in {
            "SPARKRISE_RELEASE_ID": "t",
            "SPARKRISE_DB_USER": "u",
            "SPARKRISE_DB_PASSWORD": "p",
            "SPARKRISE_REDIS_CACHE_PASSWORD": "c",
            "SPARKRISE_REDIS_WORK_PASSWORD": "w",
        }.items():
            monkeypatch.setenv(k, v)
        from sparkrise.runtime.celery_app import create_celery

        app = create_celery()
        conf = app.conf
        # 序列化/协议
        assert conf.task_protocol == 2
        # ACK 语义
        assert conf.task_acks_late is True
        assert conf.task_acks_on_failure_or_timeout is True
        assert conf.task_reject_on_worker_lost is False
        assert conf.task_retry_on_worker_lost is False
        # 不叠加重试 / 不自动建队列
        assert conf.task_publish_retry is False
        assert conf.task_create_missing_queues is False
        # 时限：软 840 < 硬 900 < visibility 1800
        assert conf.task_soft_time_limit == 840
        assert conf.task_time_limit == 900
        assert conf.broker_transport_options["visibility_timeout"] == 1800
        assert conf.visibility_timeout == 1800
        assert conf.task_time_limit < conf.visibility_timeout
        # 断连收敛
        assert conf.worker_cancel_long_running_tasks_on_connection_loss is True
        # 无结果后端 / 无远控
        assert conf.task_ignore_result is True
        assert conf.task_store_errors_even_if_ignored is False
        assert conf.worker_enable_remote_control is False
        assert conf.worker_send_task_events is False
        assert conf.task_send_sent_event is False
