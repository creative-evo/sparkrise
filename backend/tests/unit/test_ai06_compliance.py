"""AI-06 确定性合规引擎单测（31 §13.6 / 32 §5）。

## 为什么直接测引擎而不是 HTTP

判定逻辑被刻意做成纯函数（``application/compliance.py``）：吃冻结输入、给
SafetyReviewView。命中/不命中/缺规则三条路径不依赖 DB、模型或时钟，
所以能在 unit 层钉死，再对 ``_decide`` 做变异验证（恒 allow → 本文件必红）。

## 覆盖的策略点

- 中文子串、英文词边界（notebook ≠ book；bestseller 不命中 best）
- NFC + casefold（组合字符、大小写折衷）
- 命中给 reject + 精确 text_range + 脱敏 safe_message
- 不命中给 allow 但 compliance_score=null（不许 allow 自动 100）
- 缺规则（banned_words=None）给 needs_review，checks=unknown，绝不伪造 allow
- 同一输入字节级可复现（decision_hash 稳定）
"""

from __future__ import annotations

import unicodedata

from sparkrise.modules.asset.application import compliance as engine


def _review(text: str, zh: list[str] | None = None, en: list[str] | None = None, **kw):  # type: ignore[no-untyped-def]
    """构造冻结输入；``banned_words=None`` 需显式传 None（不是缺省）。"""
    banned = None
    if zh is not None or en is not None:
        banned = engine.BannedWords(zh=zh or [], en=en or [])
    return engine.ReviewInput(
        source_ref="compliance_input:test",
        text=text,
        banned_words=banned,
        evaluated_at="2026-01-01T00:00:00Z",
        **kw,
    )


class TestBannedWordMatching:
    """32:130 的匹配语义：中文子串 / 英文词边界 / NFC / casefold。"""

    def test_zh_substring_hit(self) -> None:
        r = engine.evaluate(_review("本店第一品牌", zh=["第一"]))
        assert r.decision == "reject"
        zh_check = next(c for c in r.checks if c.rule_id == engine.RULE_ZH)
        assert zh_check.status == "fail"
        assert len(r.violations) == 1
        assert r.violations[0].locator.char_start == 2
        assert r.violations[0].locator.char_end == 4

    def test_en_word_boundary_hit_and_partial_miss(self) -> None:
        # "best" 在 "bestseller" 里不算整词命中，"say best now" 才算。
        miss = engine.evaluate(_review("a bestseller story", en=["best"]))
        assert miss.decision == "allow"
        assert next(c for c in miss.checks if c.rule_id == engine.RULE_EN).status == "pass"

        hit = engine.evaluate(_review("say best now", en=["best"]))
        assert hit.decision == "reject"
        assert len(hit.violations) == 1

    def test_notebook_does_not_hit_book(self) -> None:
        """32:130 明令：notebook 不得当 book 整词命中。"""
        r = engine.evaluate(_review("a notebook on the desk", en=["book"]))
        assert r.decision == "allow"

    def test_en_case_insensitive(self) -> None:
        r = engine.evaluate(_review("Say BEST now", en=["best"]))
        assert r.decision == "reject"

    def test_nfc_and_casefold(self) -> None:
        """组合字符与预组合字符归一化后应一致命中。"""
        decomposed = "Cafe\u0301 Best"  # e + 组合尖音
        r = engine.evaluate(
            _review(decomposed, zh=[unicodedata.normalize("NFC", "Café")])
        )
        assert r.decision == "reject"

    def test_empty_word_is_ignored(self) -> None:
        """空串会让子串 includes('') 恒真，必须挡掉。"""
        r = engine.evaluate(_review("anything", zh=["  ", ""]))
        assert r.decision == "allow"

    def test_hits_keep_source_offsets_after_casefold(self) -> None:
        """ß→ss 这类一字变多字，text_range 仍落在原串下标上。"""
        r = engine.evaluate(_review("STRASSE straße", en=["strasse"]))
        assert r.decision == "reject"
        # 原串：STRASSE(0..6) + 空格(7) + straße(8..13)；ß 折叠成 ss 后仍是原位
        starts = sorted(v.locator.char_start for v in r.violations)
        assert starts == [0, 8]


class TestDecisionStructure:
    """31:535 判定结构：decision / score / checks / violations / hash。"""

    def test_clean_text_allow_but_no_fake_score(self) -> None:
        r = engine.evaluate(_review("一篇正常文案", zh=["第一"], en=["best"]))
        assert r.decision == "allow"
        assert r.compliance_score is None
        assert r.score_method_ref is None
        assert r.schema_version == "safety-review.v1"
        assert all(c.status == "pass" for c in r.checks)

    def test_hit_reject_has_safe_violation(self) -> None:
        r = engine.evaluate(_review("第一品牌", zh=["第一"]))
        assert r.decision == "reject"
        v = r.violations[0]
        assert v.rule_id == engine.RULE_ZH
        assert v.locator.kind == "text"
        assert v.safe_message and len(v.safe_message) <= engine.MAX_MESSAGE
        assert v.remediation and len(v.remediation) <= engine.MAX_MESSAGE
        # 脱敏：safe_message 只回注册词与规则，不回整段被检正文
        assert "第一品牌" not in v.safe_message

    def test_missing_rules_never_fake_allow(self) -> None:
        """品牌档案/依赖缺失 → needs_review + checks=unknown，绝不 allow。"""
        r = engine.evaluate(_review("任意文案"))
        assert r.decision == "needs_review"
        assert all(c.status == "unknown" for c in r.checks)
        assert r.compliance_score is None

    def test_unknown_not_applicable_for_required_rules(self) -> None:
        """31:535 必需未知不能标 not_applicable。"""
        r = engine.evaluate(_review("任意文案"))
        assert not any(c.status == "not_applicable" for c in r.checks)

    def test_decision_hash_deterministic(self) -> None:
        a = engine.evaluate(_review("say best", en=["best"]))
        b = engine.evaluate(_review("say best", en=["best"]))
        assert a.decision_hash == b.decision_hash
        assert a.model_dump() == b.model_dump()

    def test_rule_refs_present(self) -> None:
        r = engine.evaluate(_review("clean", en=["best"]))
        assert r.rule_refs == [
            f"{engine.RULE_ZH}@{engine.RULE_VERSION}",
            f"{engine.RULE_EN}@{engine.RULE_VERSION}",
        ]

    def test_violation_page_cap_and_cursor(self) -> None:
        """31:537 每页 ≤100，超出用 cursor 指示。"""
        text = " ".join(["第一"] * 105)
        r = engine.evaluate(_review(text, zh=["第一"]))
        assert len(r.violations) == engine.MAX_VIOLATIONS
        assert r.next_violation_cursor == "2"


class TestBrandvaultEvidence:
    """B06：brandvault 基础规则作为额外证据（66 §2 B06）。"""

    def test_bv_violation_rejects(self) -> None:
        r = engine.evaluate(
            _review(
                "普通文案",
                brandvault=engine.BrandvaultCheckResult(violations=["含违禁色差"]),
            )
        )
        assert r.decision == "reject"
        bv_check = next(c for c in r.checks if c.rule_id == engine.RULE_BV)
        assert bv_check.status == "fail"
        assert any(v.rule_id == engine.RULE_BV for v in r.violations)

    def test_bv_unavailable_needs_review(self) -> None:
        r = engine.evaluate(
            _review("普通文案", brandvault=engine.BrandvaultCheckResult(unavailable=True))
        )
        assert r.decision == "needs_review"
        bv_check = next(c for c in r.checks if c.rule_id == engine.RULE_BV)
        assert bv_check.status == "unknown"

    def test_bv_pass_keeps_local_decision(self) -> None:
        r = engine.evaluate(
            _review(
                "普通文案",
                zh=[],
                en=[],
                brandvault=engine.BrandvaultCheckResult(),
            )
        )
        assert r.decision == "allow"
        bv_check = next(c for c in r.checks if c.rule_id == engine.RULE_BV)
        assert bv_check.status == "pass"

    def test_no_bv_check_when_absent(self) -> None:
        r = engine.evaluate(_review("普通文案", zh=[], en=[]))
        assert not any(c.rule_id == engine.RULE_BV for c in r.checks)
        assert engine.RULE_BV not in r.rule_refs
