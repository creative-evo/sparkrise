"""plan 模块仓储契约测试（计划/内容项/剧本版本）。

真实 MySQL 的 20 场景 53 项验证已在 WL-140 完成。
"""

from __future__ import annotations

import inspect
from pathlib import Path

from sparkrise.modules.plan.infrastructure.persistence.repositories import (
    CONTENT_ITEM_STATUS,
    PLAN_STATUS,
    PRODUCT_STAGES,
    SCRIPT_VERSION_STATUS,
    ContentItemRepository,
    PlanRepository,
    ScriptRevisionRepository,
    script_fingerprint,
)

PLAN_FILE = (
    Path(__file__).resolve().parents[2]
    / "src" / "sparkrise" / "modules" / "plan"
    / "infrastructure" / "persistence" / "repositories.py"
)


class TestConfirmTriple:
    """**确认三件套**：current / confirmed / confirmed_hash / requires_reconfirmation。"""

    def test_all_four_fields_used(self) -> None:
        src = PLAN_FILE.read_text(encoding="utf-8")
        for f in (
            "current_script_revision_id",
            "confirmed_script_revision_id",
            "confirmed_hash",
            "requires_reconfirmation",
        ):
            assert f in src, f"缺 {f}"

    def test_confirm_records_fingerprint(self) -> None:
        """确认时必须记录**当时内容**的指纹。"""
        src = inspect.getsource(ContentItemRepository.confirm_script)
        assert "confirmed_hash = :fp" in src
        assert "script_fingerprint" in src

    def test_confirm_clears_reconfirmation(self) -> None:
        src = inspect.getsource(ContentItemRepository.confirm_script)
        assert "requires_reconfirmation = 0" in src

    def test_switch_detects_content_change(self) -> None:
        """切版本时比对指纹——不同则置 ``requires_reconfirmation=1``。"""
        src = inspect.getsource(ContentItemRepository.set_current_script)
        assert "confirmed_hash" in src
        assert "requires_reconfirmation = :need" in src

    def test_first_set_does_not_flag(self) -> None:
        """**首次设置不该置重确认**——还没确认过，谈不上"重新"。"""
        src = inspect.getsource(ContentItemRepository.set_current_script)
        assert 'cur["confirmed_script_revision_id"] is not None' in src

    def test_can_produce_three_checks(self) -> None:
        """生产前三条件：有剧本 / 已确认 / 不需重确认。"""
        src = inspect.getsource(ContentItemRepository.can_produce)
        assert "no_script" in src
        assert "not_confirmed" in src
        assert "requires_reconfirmation" in src

    def test_confirm_requires_current_script(self) -> None:
        src = inspect.getsource(ContentItemRepository.confirm_script)
        assert "没有剧本可确认" in src


class TestScriptFingerprint:
    def test_includes_title(self) -> None:
        """只算 script 的话，改标题不算内容变——用户确认的就不是当前内容。"""
        a = script_fingerprint("标题A", "正文", None)
        b = script_fingerprint("标题B", "正文", None)
        assert a != b

    def test_includes_storyboard(self) -> None:
        a = script_fingerprint("标题", "正文", [{"shot": 1}])
        b = script_fingerprint("标题", "正文", [{"shot": 2}])
        assert a != b

    def test_includes_script(self) -> None:
        assert script_fingerprint("t", "a", None) != script_fingerprint("t", "b", None)

    def test_deterministic(self) -> None:
        assert script_fingerprint("t", "s", [{"x": 1}]) == script_fingerprint(
            "t", "s", [{"x": 1}]
        )

    def test_32_bytes(self) -> None:
        assert len(script_fingerprint("t", "s", None)) == 32


class TestScriptRevision:
    def test_version_no_auto_increments(self) -> None:
        """``version_no`` 在同一 ``content_id`` 内从 1 递增。"""
        src = inspect.getsource(ScriptRevisionRepository.create)
        assert "MAX(version_no)" in src

    def test_input_hash_recorded(self) -> None:
        """``input_hash`` 记录生成输入——回答「这版用什么参数生成」。"""
        src = inspect.getsource(ScriptRevisionRepository.create)
        assert "input_hash" in src

    def test_script_required(self) -> None:
        src = inspect.getsource(ScriptRevisionRepository.create)
        assert "script 不能为空" in src

    def test_no_update_method(self) -> None:
        """版本**不可变**——仓储不应有更新剧本内容的方法。"""
        src = inspect.getsource(ScriptRevisionRepository)
        methods = [
            ln.split("(")[0].replace("async def ", "").strip()
            for ln in src.splitlines() if "async def " in ln
        ]
        assert set(methods) == {"create", "get", "list_for_content"}, (
            f"版本仓储不应有额外方法: {methods}"
        )


class TestPlan:
    def test_product_stage_whitelist(self) -> None:
        assert PRODUCT_STAGES == {"launch", "growth", "mature", "decline"}
        src = inspect.getsource(PlanRepository.create)
        assert "PRODUCT_STAGES" in src

    def test_period_order_checked(self) -> None:
        src = inspect.getsource(PlanRepository.create)
        assert "period_end < period_start" in src

    def test_budget_currency_pair(self) -> None:
        """与 ``asset_product_profile`` 同规则：金额与币种成对。"""
        src = inspect.getsource(PlanRepository.create)
        assert "(budget is None) != (pricing_currency is None)" in src

    def test_currency_uppercased(self) -> None:
        src = inspect.getsource(PlanRepository.create)
        assert "pricing_currency.strip().upper()" in src

    def test_negative_budget_rejected(self) -> None:
        src = inspect.getsource(PlanRepository.create)
        assert "budget < 0" in src

    def test_stale_run_version_rejected(self) -> None:
        """与 ``asset_parse_task`` 同构：防陈旧 worker 回写。"""
        src = inspect.getsource(PlanRepository.advance_generation)
        assert "last_run_version = :rv" in src
        assert "陈旧" in src

    def test_confirm_requires_ready(self) -> None:
        """只有 ``ready`` 状态可确认——草稿或生成中不能确认。"""
        src = inspect.getsource(PlanRepository.confirm)
        assert "status = 'ready'" in src

    def test_soft_delete_sets_archived(self) -> None:
        src = inspect.getsource(PlanRepository.soft_delete)
        assert "status = 'archived'" in src

    def test_status_values(self) -> None:
        assert "draft" in PLAN_STATUS
        assert "confirmed" in PLAN_STATUS
        assert "archived" in PLAN_STATUS


class TestContentItem:
    def test_create_leaves_pointer_null(self) -> None:
        """`26` 指针后置：先建主记录，插版本后回填。"""
        src = inspect.getsource(ContentItemRepository.create)
        assert "NULL, NULL," in src

    def test_status_values(self) -> None:
        assert "draft" in CONTENT_ITEM_STATUS
        assert "confirmed" in CONTENT_ITEM_STATUS

    def test_cas_on_all_mutations(self) -> None:
        for fn in (
            ContentItemRepository.set_current_script,
            ContentItemRepository.confirm_script,
        ):
            src = inspect.getsource(fn)
            assert "revision = :rev" in src


class TestStatusEnums:
    def test_script_version_status(self) -> None:
        assert SCRIPT_VERSION_STATUS == {"draft", "ready", "confirmed", "superseded"}


class TestBoundaries:
    def test_only_plan_tables(self) -> None:
        import re

        src = PLAN_FILE.read_text(encoding="utf-8")
        tables = {
            t.lower()
            for t in re.findall(r"(?:FROM|JOIN|UPDATE|INTO)\s+(plan_[a-z_]+)", src)
        }
        # LEFT JOIN 里也只剩 plan_ 前缀表
        allowed = {
            "plan_plan", "plan_content_item", "plan_script_revision",
        }
        unknown = tables - allowed
        assert not unknown, f"意外引用 {unknown}"

    def test_uses_timezone_helpers(self) -> None:
        src = PLAN_FILE.read_text(encoding="utf-8")
        assert "ensure_utc" in src
        assert "to_db_naive" in src

    def test_no_orm(self) -> None:
        src = PLAN_FILE.read_text(encoding="utf-8")
        assert "declarative_base" not in src
        assert "from sqlalchemy.orm" not in src
