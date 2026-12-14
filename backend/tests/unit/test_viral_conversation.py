"""viral / conversation / insight / asset 剩余 8 表契约测试。

真库 54 项验证已在 WL-152 完成（`/tmp/e2e_vc.py`）。
"""

from __future__ import annotations

import ast
import inspect
import re
import textwrap

import pytest

from sparkrise.common.contracts.errors import ValidationError
from sparkrise.modules.asset.infrastructure.persistence.repositories import (
    IndexSyncTaskRepository,
)
from sparkrise.modules.conversation.infrastructure.persistence.repositories import (
    CONVERSATION_STATUS,
    MESSAGE_ROLES,
    MESSAGE_STATUS,
    TURN_STATUS,
    ConversationMessageRepository,
    ConversationRepository,
    ConversationTurnRepository,
)
from sparkrise.modules.insight.infrastructure.persistence.repositories import (
    IMPORT_STATUS,
    SYNC_STATUS,
    DataImportRepository,
    ImportRowErrorRepository,
    SyncTaskRepository,
)
from sparkrise.modules.viral.infrastructure.persistence.repositories import (
    VERSION_STATUS,
    VIRAL_VIDEO_STATUS,
    WRITE_STYLES,
    ViralVersionRepository,
    ViralVideoRepository,
)


def _code_of(fn) -> str:
    tree = ast.parse(textwrap.dedent(inspect.getsource(fn)))
    node = tree.body[0]
    body = node.body
    if body and isinstance(body[0], ast.Expr) and isinstance(
        getattr(body[0], "value", None), ast.Constant
    ) and isinstance(body[0].value.value, str):
        body = body[1:]
    return "\n".join(ast.unparse(n) for n in body)


def _has(src: str, pattern: str) -> bool:
    return re.search(pattern, src) is not None


class TestViralVersion:
    def test_version_no_from_max(self) -> None:
        """文案版本用 ``MAX+1``，靠唯一键兜底。

        与 `workflow_run` 不同（那里用独立计数器行避免热点争抢）——
        文案版本量小，MAX+1 更简单。
        """
        src = _code_of(ViralVersionRepository.create)
        assert "MAX(version_no)" in src

    def test_confirm_retires_old_first(self) -> None:
        """确认新版本前先把旧的置 ``superseded``。

        否则同一 viral 会有两条 ``confirmed``，
        「取当前已确认版本」会拿到不确定的一行。
        """
        src = _code_of(ViralVersionRepository.confirm)
        assert src.index("status = 'superseded'") < src.index(
            "assignments={"
        )

    def test_confirm_only_from_draft(self) -> None:
        src = _code_of(ViralVersionRepository.confirm)
        assert "status = 'draft'" in src

    def test_write_style_validated(self) -> None:
        src = _code_of(ViralVersionRepository.create)
        assert "write_style not in WRITE_STYLES" in src

    def test_script_required(self) -> None:
        src = _code_of(ViralVersionRepository.create)
        assert "adapted_script 不能为空" in src

    def test_get_confirmed_orders_desc(self) -> None:
        src = _code_of(ViralVersionRepository.get_confirmed)
        assert "ORDER BY version_no DESC" in src

    def test_status_enums(self) -> None:
        assert VERSION_STATUS == {"draft", "confirmed", "superseded"}
        assert "real_life" in WRITE_STYLES


class TestViralVideo:
    def test_handoff_idempotent(self) -> None:
        """``uk (tenant, handoff_command_id)``——**连点不能生成两条视频**。"""
        src = _code_of(ViralVideoRepository.handoff)
        assert "handoff_command_id = :c" in src
        assert _has(src, r"created.:\s*False")

    def test_source_revision_positive(self) -> None:
        src = _code_of(ViralVideoRepository.handoff)
        assert "source_revision 必须 >= 1" in src

    def test_status_enum(self) -> None:
        assert "handed_off" in VIRAL_VIDEO_STATUS
        assert "running" in VIRAL_VIDEO_STATUS


class TestConversationCounters:
    """会话用**原子计数器**，不用 ``MAX+1``。"""

    def test_alloc_turn_uses_increment(self) -> None:
        """``UPDATE SET next_turn_no = next_turn_no + 1`` 是原子的。

        会话消息高频写入，``MAX+1`` 并发下撞键概率高。
        """
        src = _code_of(ConversationRepository.alloc_turn_no)
        assert "next_turn_no = next_turn_no + 1" in src
        assert "MAX(" not in src

    def test_alloc_message_uses_increment(self) -> None:
        src = _code_of(ConversationRepository.alloc_message_seq)
        assert "next_message_seq = next_message_seq + 1" in src
        assert "MAX(" not in src

    def test_alloc_returns_pre_increment(self) -> None:
        """返回的是**分配前**的值（本次可用编号）。"""
        src = _code_of(ConversationRepository.alloc_turn_no)
        assert "return int(cur) - 1" in src

    def test_soft_delete_sets_purge_after(self) -> None:
        """软删设定 ``purge_after`` 而非立即删——删除要有冷静期。"""
        src = _code_of(ConversationRepository.soft_delete)
        assert "purge_after" in src
        assert "purge_delay_days" in src

    def test_list_purgeable_requires_deleted(self) -> None:
        src = _code_of(ConversationRepository.list_purgeable)
        assert "deleted_at IS NOT NULL AND purged_at IS NULL" in src

    def test_status_enum(self) -> None:
        assert CONVERSATION_STATUS == {"active", "archived", "purging", "purged"}


class TestConversationTurn:
    """**``active_conversation_id`` 唯一**是防连点的核心。"""

    def test_active_slot_only_when_in_progress(self) -> None:
        """非终态才占用活跃槽，终态为 NULL。

        ``uk (tenant, owner, active_conversation_id)`` 靠 NULL 不参与
        唯一判定来允许「历史多轮、同时只一轮」。
        """
        src = _code_of(ConversationTurnRepository.create)
        assert _has(src, r"conversation_id if status in .* else None")

    def test_finish_clears_active_slot(self) -> None:
        """**``finish`` 必须清 ``active_conversation_id``**。

        忘了清 → 该用户永远无法发起下一轮（唯一键一直占着），
        且不会抛异常，是纯静默故障。
        """
        src = _code_of(ConversationTurnRepository.finish)
        assert _has(src, r"active_conversation_id.:\s*None")

    def test_finish_only_terminal(self) -> None:
        src = _code_of(ConversationTurnRepository.finish)
        assert _has(src, r"status not in .*succeeded.*failed.*cancelled")

    def test_privacy_epoch_required(self) -> None:
        """``accepted_privacy_epoch`` 必填——记录用户接受的是第几版隐私协议。"""
        src = _code_of(ConversationTurnRepository.create)
        assert "accepted_privacy_epoch 必须 >= 1" in src

    def test_context_id_and_hash_both_stored(self) -> None:
        """id 清单可读、hash 可校验，两者都要。

        消息被脱敏后内容变了 hash 对不上，但 id 清单还在，
        仍可追溯「当时用的是哪几条」。
        """
        src = _code_of(ConversationTurnRepository.create)
        assert "context_message_ids" in src
        assert "context_hash" in src

    def test_status_enum(self) -> None:
        assert TURN_STATUS == {"accepted", "running", "succeeded", "failed", "cancelled"}


class TestConversationMessage:
    def test_role_validated(self) -> None:
        src = _code_of(ConversationMessageRepository.append)
        assert "role not in MESSAGE_ROLES" in src

    def test_seq_positive(self) -> None:
        src = _code_of(ConversationMessageRepository.append)
        assert "seq 必须 >= 1" in src

    def test_content_hash_stored(self) -> None:
        src = _code_of(ConversationMessageRepository.append)
        assert "content_hash" in src

    def test_redact_keeps_row(self) -> None:
        """**脱敏不删行**——删了就无法证明「这里原来有内容、何时被脱敏」。"""
        src = _code_of(ConversationMessageRepository.redact)
        assert "DELETE" not in src
        assert "redacted_at" in src
        assert "[REDACTED]" in src

    def test_redact_only_once(self) -> None:
        src = _code_of(ConversationMessageRepository.redact)
        assert "redacted_at IS NULL" in src

    def test_incremental_fetch(self) -> None:
        """``after_seq`` 支持增量拉取（SSE 断线重连）。"""
        src = _code_of(ConversationMessageRepository.list_for_conversation)
        assert "seq > :after" in src
        assert "ORDER BY seq" in src

    def test_roles_and_status(self) -> None:
        assert MESSAGE_ROLES == {"user", "assistant", "system", "tool"}
        assert "redacted" in MESSAGE_STATUS


class TestDataImport:
    def test_import_hash_includes_caliber(self) -> None:
        """**``caliber_version`` 必须进 hash**。

        同一份文件用不同口径导入是两次不同的导入，
        不是同一批次的重复。口径变了 hash 必须变。
        """
        src = _code_of(DataImportRepository.create)
        assert _has(src, r"caliber_version.:\s*caliber_version")

    def test_command_id_idempotent(self) -> None:
        src = _code_of(DataImportRepository.create)
        assert "command_id = :c" in src

    def test_caliber_required(self) -> None:
        src = _code_of(DataImportRepository.create)
        assert "口径必须版本化" in src

    def test_finish_uses_run_version_guard(self) -> None:
        """**``last_run_version`` 防陈旧 worker 覆盖新结果**。"""
        src = _code_of(DataImportRepository.finish)
        assert "last_run_version = :__rv" in src
        assert _has(src, r"__rv.\]")

    def test_finish_only_terminal(self) -> None:
        src = _code_of(DataImportRepository.finish)
        assert _has(src, r"status in .*parsing.*importing")

    def test_status_enum(self) -> None:
        assert IMPORT_STATUS == {
            "parsing", "parsed", "importing", "succeeded", "failed", "cancelled",
        }


class TestImportRowError:
    def test_dedup_key(self) -> None:
        """``uk (tenant, import_id, row_no, column, error_code)``。

        重试导入时不会堆重复错误。
        """
        src = _code_of(ImportRowErrorRepository.record)
        assert "row_no = :r" in src
        assert "column_name = :c" in src
        assert "error_code = :e" in src

    def test_safe_detail_required(self) -> None:
        """``safe_detail`` 必须**不含原始数据值**（可能含 PII）。"""
        src = _code_of(ImportRowErrorRepository.record)
        assert "safe_detail 不能为空" in src

    def test_source_row_hash_stored(self) -> None:
        """存 hash 不存原行——原行可能含敏感数据。"""
        src = _code_of(ImportRowErrorRepository.record)
        assert "source_row_hash" in src


class TestSyncTask:
    def test_window_order_validated(self) -> None:
        """``window_end > window_start``——反了会拉到空集且不报错。"""
        src = _code_of(SyncTaskRepository.create)
        assert "window_end 必须晚于 window_start" in src

    def test_command_id_idempotent(self) -> None:
        src = _code_of(SyncTaskRepository.create)
        assert "command_id = :c" in src

    def test_cursor_saved_on_success(self) -> None:
        """成功后保存新 cursor 供下次增量。"""
        src = _code_of(SyncTaskRepository.finish)
        assert "cursor_ref" in src

    def test_finish_uses_run_version_guard(self) -> None:
        src = _code_of(SyncTaskRepository.finish)
        assert "last_run_version = :__rv" in src

    def test_status_enum(self) -> None:
        assert SYNC_STATUS == {"running", "succeeded", "failed", "cancelled"}


class TestIndexSyncTask:
    def test_event_id_dedup(self) -> None:
        """同一事件不该产生两条同步任务。"""
        src = _code_of(IndexSyncTaskRepository.park)
        assert "event_id = :e" in src
        assert _has(src, r"duplicate.:\s*True")

    def test_operation_whitelist(self) -> None:
        src = _code_of(IndexSyncTaskRepository.park)
        assert _has(src, r"operation not in .*upsert.*delete")

    def test_claim_uses_cas(self) -> None:
        """领取用条件更新（``status IN ('pending','failed')``）。

        两个 worker 同时扫到同一行时，只有一个能抢到。
        """
        src = _code_of(IndexSyncTaskRepository.claim_batch)
        assert "status IN ('pending', 'failed')" in src
        assert "rowcount" in src

    def test_fail_delays_next_attempt(self) -> None:
        """失败递增 ``attempts`` 并推迟 ``next_attempt_at``。"""
        src = _code_of(IndexSyncTaskRepository.finish)
        assert "attempts = attempts + 1" in src
        assert "next_attempt_at" in src

    def test_success_records_tree_revision(self) -> None:
        """成功后记录 ``applied_tree_revision``，供「树已变需重算」判断。"""
        src = _code_of(IndexSyncTaskRepository.finish)
        assert "applied_tree_revision" in src

    def test_target_tree_revision_kept(self) -> None:
        """入队时记录树版本——执行时若树已变，需要重新取快照。"""
        src = _code_of(IndexSyncTaskRepository.park)
        assert "target_tree_revision" in src


class TestNoInsertIgnoreInRepos:
    """**仓储代码里不许出现 ``INSERT IGNORE``**（真库踩过）。"""

    def test_no_insert_ignore(self) -> None:
        """**四个模块的仓储代码里都不许出现 ``INSERT IGNORE``**。

        WL-151 / WL-152 两次踩坑：它会把 FK 失败、数据超长等真实错误
        一起吞掉，后面报 1452 却看不出根因。
        """
        import sparkrise.modules.asset.infrastructure.persistence.repositories as a
        import sparkrise.modules.conversation.infrastructure.persistence.repositories as c
        import sparkrise.modules.insight.infrastructure.persistence.repositories as i
        import sparkrise.modules.viral.infrastructure.persistence.repositories as v

        for mod in (v, c, i, a):
            src = inspect.getsource(mod)
            assert "INSERT IGNORE" not in src.upper().replace("INSERT_IGNORE", ""), (
                mod.__name__
            )


class TestViralSource:
    """爆款素材主表。真库 22 项验证在 WL-157。"""

    def test_import_type_determines_required_field(self) -> None:
        """``import_type`` 决定哪个来源字段必填。

        三种来源（url / text / object）各有用例，缺字段即拒绝——
        否则会存进一条「既没 url 也没 text」的空素材。
        """
        src = __import__("ast").unparse(
            __import__("ast").parse(
                __import__("textwrap").dedent(
                    __import__("inspect").getsource(
                        __import__(
                            "sparkrise.modules.viral.infrastructure.persistence.repositories",
                            fromlist=["x"],
                        ).ViralRepository.import_source
                    )
                )
            ).body[0].body[1:]
        ) if False else ""
        repo = __import__(
            "sparkrise.modules.viral.infrastructure.persistence.repositories",
            fromlist=["x"],
        ).ViralRepository
        import inspect as _i

        code = inspect.getsource(repo.import_source)
        assert "import_type=url 时 source_url 必填" in code
        assert "import_type=text 时 source_text 必填" in code
        assert "import_type=object 时 source_object_id 必填" in code

    def test_rights_declaration_required(self) -> None:
        """**版权合规第一道门**：没有权利声明不能导入。"""
        from sparkrise.modules.viral.infrastructure.persistence.repositories import (
            ViralRepository,
        )
        import inspect as _i

        code = _i.getsource(ViralRepository.import_source)
        assert "rights_declaration 不能为空" in code
        assert "版权合规第一道门" in code

    def test_structure_required(self) -> None:
        from sparkrise.modules.viral.infrastructure.persistence.repositories import (
            ViralRepository,
        )
        import inspect as _i

        code = _i.getsource(ViralRepository.import_source)
        assert "structure 不能为空" in code

    def test_source_revision_guard(self) -> None:
        """**素材被改后，旧的结构拆解回写必须被拒**。

        ``source_revision`` 参与 CAS 守卫。用户改了原素材，
        旧任务跑完的结构对不上新内容。
        """
        from sparkrise.modules.viral.infrastructure.persistence.repositories import (
            ViralRepository,
        )
        import inspect as _i

        code = _i.getsource(ViralRepository.mark_structured)
        assert "source_revision = :__srev" in code
        assert 'params["__srev"]' in code

    def test_compliance_confirm_only_once(self) -> None:
        from sparkrise.modules.viral.infrastructure.persistence.repositories import (
            ViralRepository,
        )
        import inspect as _i

        code = _i.getsource(ViralRepository.confirm_compliance)
        assert "compliance_confirmed = 0" in code

    def test_soft_delete_keeps_row(self) -> None:
        """软删保留原文供审计，不物理删。"""
        from sparkrise.modules.viral.infrastructure.persistence.repositories import (
            ViralRepository,
        )
        import inspect as _i

        code = _i.getsource(ViralRepository.soft_delete)
        assert "DELETE" not in code
        assert "deleted_at" in code

    def test_pointer_postponed(self) -> None:
        """``current_version_id`` 只移动指针，不删版本。"""
        from sparkrise.modules.viral.infrastructure.persistence.repositories import (
            ViralRepository,
        )
        import inspect as _i

        code = _i.getsource(ViralRepository.set_current_version)
        assert "current_version_id" in code
        assert "DELETE" not in code
