"""ops 三件套（告警/死信/配置）契约测试。

真库 42 项验证已在 WL-150 完成（`/tmp/e2e_ops.py`）。
"""

from __future__ import annotations

import ast
import inspect
import re
import textwrap

import pytest


def _has(src: str, pattern: str) -> bool:
    """按**正则**判断代码里是否有某构造。

    ``ast.unparse`` 会把双引号统一改成单引号，所以不能直接比字符串字面量。
    """
    return re.search(pattern, src) is not None

from sparkrise.common.contracts.errors import ValidationError
from sparkrise.common.ops import (
    ALERT_SCOPE_KINDS,
    ALERT_STATUS,
    CONFIG_SCOPE_KINDS,
    CONFIG_STATUS,
    DEAD_STATUS,
    DELIVERY_STATUS,
    SEVERITIES,
    AlertRepository,
    ConfigurationRepository,
    DeadLetterRepository,
    compute_scope_key,
)


def _code_of(fn) -> str:
    """去掉 docstring 的真实代码（AST）。docstring 里常提到被禁写法。"""
    tree = ast.parse(textwrap.dedent(inspect.getsource(fn)))
    node = tree.body[0]
    body = node.body
    if body and isinstance(body[0], ast.Expr) and isinstance(
        getattr(body[0], "value", None), ast.Constant
    ) and isinstance(body[0].value.value, str):
        body = body[1:]
    return "\n".join(ast.unparse(n) for n in body)


class TestScopeKeyComputation:
    """``scope_key`` 的应用侧计算必须与 DDL 生成列**逐字对应**。"""

    def test_platform(self) -> None:
        assert compute_scope_key("platform") == "platform"

    def test_tenant(self) -> None:
        assert compute_scope_key("tenant", tenant_id="t1") == "tenant:t1"

    def test_workspace(self) -> None:
        assert compute_scope_key("workspace", workspace_id="w1") == "workspace:w1"

    def test_library(self) -> None:
        assert compute_scope_key("library", library_id="l1") == "library:l1"

    def test_business_node_prefix_is_node_not_business_node(self) -> None:
        """**生成列用的是 ``node:`` 前缀，不是 ``business_node:``**。

        DDL 的 CASE 写的是 ``concat('node:', business_node_id)``。
        写错前缀会让应用层算的 key 与 DB 算的 key 不同，
        「按 scope_key 聚合」永远聚合不到一起。
        """
        assert (
            compute_scope_key("business_node", business_node_id="n1") == "node:n1"
        )

    def test_missing_id_rejected(self) -> None:
        for kind in ("tenant", "workspace", "library", "business_node"):
            with pytest.raises(ValidationError):
                compute_scope_key(kind)

    def test_unknown_kind_rejected(self) -> None:
        with pytest.raises(ValidationError, match="scope_kind"):
            compute_scope_key("global")

    def test_config_kinds_match_ddl_case_branches(self) -> None:
        """5 种 scope_kind 必须与生成列 CASE 的分支数一致。

        多一个值会算出 NULL，写库直接失败。
        """
        assert CONFIG_SCOPE_KINDS == {
            "platform", "tenant", "workspace", "library", "business_node",
        }
        assert len(CONFIG_SCOPE_KINDS) == 5

    def test_alert_kinds_only_two(self) -> None:
        """告警只有 tenant / platform——「谁出问题了」只有这两层。"""
        assert ALERT_SCOPE_KINDS == {"tenant", "platform"}


class TestGeneratedColumnTrap:
    """``configuration_*.scope_key`` 是 STORED GENERATED，**绝不能写**。"""

    def test_version_insert_omits_scope_key(self) -> None:
        src = _code_of(ConfigurationRepository.publish_version)
        # 取 INSERT 的列清单
        assert "scope_key" not in src.split(") VALUES")[0].split("INSERT INTO")[-1]

    def test_binding_insert_omits_scope_key(self) -> None:
        src = _code_of(ConfigurationRepository._ensure_binding)
        assert "scope_key" not in src.split(") VALUES")[0].split("INSERT INTO")[-1]

    def test_docstring_warns_3105(self) -> None:
        """必须留下 3105 的告警注释，否则后人会顺手加上这一列。"""
        src = inspect.getsource(ConfigurationRepository)
        assert "3105" in src or "STORED GENERATED" in src

    def test_select_still_uses_scope_key(self) -> None:
        """不写不等于不读——查询仍按 ``scope_key`` 匹配。"""
        src = inspect.getsource(ConfigurationRepository.get_active)
        assert "scope_key = :sk" in src


class TestAlertAggregation:
    """告警必须聚合，否则刷屏比没告警更糟。"""

    def test_dedup_by_hash_not_type(self) -> None:
        """**dedup_key 由 payload hash 派生，不能用 alert_type 当 key**。

        同一类型可能对应多个主体（哪个用户的哪个任务），
        用类型当 key 会全部聚成一条，失去定位能力。
        """
        src = _code_of(AlertRepository.raise_alert)
        assert "dkey = _hash32(dedup_payload)" in src

    def test_unique_key_lookup(self) -> None:
        src = _code_of(AlertRepository.raise_alert)
        assert "scope_key = :sk AND dedup_key = :dk" in src

    def test_occurrences_incremented(self) -> None:
        src = _code_of(AlertRepository.raise_alert)
        assert "occurrences = occurrences + 1" in src

    def test_resolved_at_cleared_before_status(self) -> None:
        """**复活时 ``resolved_at`` 的清空必须排在 status 赋值之前**。

        MySQL 的 SET 子句右侧引用的是「本行当前值」，但同一语句里
        前面赋的值会影响后面——若先改 status 为 open，
        后面的 `CASE WHEN status='resolved'` 就永不成立，resolved_at 清不掉。

        这个 bug 在真库验证时被发现（WL-150）。
        """
        src = _code_of(AlertRepository.raise_alert)
        assert src.index('resolved_at = CASE WHEN status = ') < src.index(
            "status = CASE WHEN status = "
        )

    def test_only_resolved_revives(self) -> None:
        """只有 ``resolved`` 才复活；``acknowledged`` 保持不动。"""
        src = _code_of(AlertRepository.raise_alert)
        assert "THEN 'open'" in src
        assert "acknowledged" not in src

    def test_severity_validated(self) -> None:
        src = _code_of(AlertRepository.raise_alert)
        assert "severity not in SEVERITIES" in src

    def test_owner_service_required(self) -> None:
        """``owner_service`` 必填——不知道谁负责的告警没人会去修。"""
        src = _code_of(AlertRepository.raise_alert)
        assert "owner_service 不能为空" in src

    def test_delivery_suppressed_is_valid(self) -> None:
        """``suppressed`` 是有效状态：已有 critical 同类时不再单独推。"""
        assert "suppressed" in DELIVERY_STATUS
        assert DELIVERY_STATUS == {"pending", "sent", "failed", "suppressed"}

    def test_delivered_only_from_pending(self) -> None:
        src = _code_of(AlertRepository.mark_delivered)
        assert "delivery_status = 'pending'" in src


class TestDeadLetter:
    def test_payload_preserved(self) -> None:
        """**原文必须存**——只存 hash 只能校验不能重放。"""
        src = _code_of(DeadLetterRepository.park)
        assert "CAST(:payload AS JSON)" in src
        assert "payload_hash" in src

    def test_duplicate_message_deduped(self) -> None:
        src = _code_of(DeadLetterRepository.park)
        assert "source_message_id = :sm" in src
        assert "consumer_name = :cn" in src

    def test_hash_verified_on_read(self) -> None:
        """读原文时必须重算 hash 并返回 ``verified``。"""
        src = _code_of(DeadLetterRepository.get_payload)
        assert "actual = _hash32(payload)" in src
        assert _has(src, r"verified.:\s*actual == expected")

    def test_replay_requires_command_id(self) -> None:
        """重放必须有幂等键——否则同一条死信重放两次产生两份效果。"""
        src = _code_of(DeadLetterRepository.mark_replayed)
        assert "replay_command_id 不能为空" in src

    def test_replay_only_from_pending(self) -> None:
        src = _code_of(DeadLetterRepository.mark_replayed)
        assert "status = 'pending'" in src

    def test_discard_separate_from_replay(self) -> None:
        """``discarded`` 与 ``replayed`` 分开，便于统计「真修好了多少」。"""
        assert DEAD_STATUS == {"pending", "replayed", "discarded"}

    def test_schema_version_kept(self) -> None:
        """``message_schema_version`` 保留，重放时才知道按哪个版本解析。"""
        src = _code_of(DeadLetterRepository.park)
        assert "message_schema_version" in src


class TestConfigurationVersioning:
    """配置用「版本 + 指针」，不直接改行。"""

    def test_version_no_from_binding_not_max(self) -> None:
        """``version_no`` 取自 binding 的 ``next_version_no``。

        用 ``MAX(version_no)+1`` 在并发发布会撞唯一键。
        """
        src = _code_of(ConfigurationRepository.publish_version)
        assert _has(src, r"ver_no = int\(binding\[.next_version_no.\]\)")
        assert "MAX(version_no)" not in src

    def test_next_version_advanced_by_cas(self) -> None:
        src = _code_of(ConfigurationRepository.publish_version)
        assert _has(src, r"next_version_no.:\s*ver_no \+ 1")
        assert "cas_update(" in src

    def test_document_hash_server_side(self) -> None:
        sig = inspect.signature(ConfigurationRepository.publish_version)
        assert "document_hash" not in sig.parameters
        src = _code_of(ConfigurationRepository.publish_version)
        assert "dhash = _hash32(document)" in src

    def test_activate_retires_old_first(self) -> None:
        """**必须先退役旧的，再激活新的**。

        只激活新的会让两个版本同时 active——按 ``status='active'``
        查会拿到两行，行为不确定。
        """
        src = _code_of(ConfigurationRepository.activate)
        assert src.index("status = 'retired'") < src.index("status': 'active'")

    def test_activate_moves_pointer(self) -> None:
        src = _code_of(ConfigurationRepository.activate)
        assert _has(src, r"active_version_id.:\s*config_version_id")

    def test_get_active_verifies_hash(self) -> None:
        """取生效配置必须校验 hash——防「库里的配置被绕过应用改过」。"""
        src = _code_of(ConfigurationRepository.get_active)
        assert _has(src, r"hash_verified.:\s*actual == expected")

    def test_creator_required(self) -> None:
        """必须记录创建者，否则审计追不到是谁改的配置。"""
        src = _code_of(ConfigurationRepository.publish_version)
        assert "created_by_actor_type" in src
        assert "created_by_actor_id" in src
        assert "必须记录创建者" in src

    def test_empty_document_rejected(self) -> None:
        src = _code_of(ConfigurationRepository.publish_version)
        assert "document 不能为空" in src

    def test_versions_listed_desc(self) -> None:
        src = _code_of(ConfigurationRepository.list_versions)
        assert "ORDER BY version_no DESC" in src

    def test_status_enum(self) -> None:
        assert CONFIG_STATUS == {"draft", "active", "retired"}


class TestModuleIsolation:
    def test_all_repos_validate_module(self) -> None:
        for cls in (AlertRepository, DeadLetterRepository, ConfigurationRepository):
            with pytest.raises(ValidationError):
                cls("evil; DROP TABLE x")

    def test_table_names(self) -> None:
        assert AlertRepository("viral").table == "viral_alert_record"
        assert DeadLetterRepository("viral").table == "viral_dead_letter"
        c = ConfigurationRepository("viral")
        assert c.version_table == "viral_configuration_version"
        assert c.binding_table == "viral_configuration_binding"

    def test_nine_modules(self) -> None:
        from sparkrise.common.ops import MODULES

        assert len(MODULES) == 9


class TestEnums:
    def test_severities(self) -> None:
        assert SEVERITIES == {"info", "warning", "critical"}

    def test_alert_status(self) -> None:
        assert ALERT_STATUS == {"open", "acknowledged", "resolved"}

    def test_no_fatal_severity(self) -> None:
        """只有三级——再多会让值班员无法快速分级。"""
        assert "fatal" not in SEVERITIES
        assert len(SEVERITIES) == 3
