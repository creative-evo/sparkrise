"""AI-06 合规检查的确定性引擎（`31` §13.6 / `32` §5）。

## 为什么是纯函数

`32:130` 把禁用词、色差、Logo 定为**确定性规则**，并禁止「模型自报 allow 授权」。
所以判定只吃两块已冻结的输入：文本快照 + 品牌档案里已注册的规则；不读库、
不发模型、不碰时钟。这样判定可复现、可变异验证，也不会因为「没查出问题」
就默认放行。

## 判定口径（`31:535`）

- 任一必需规则 `fail` → `reject`
- 无 `fail` 但有必需规则 `unknown` → `needs_review`（**缺依赖不伪造 allow**）
- 全部必需规则 `pass` → `allow`，且 `compliance_score=null`（没有真实评分方法，
  不许 allow 自动 100）

## 匹配口径（`32:130`，与前端 `compliance.ts` 同语义，但不 import 前端代码）

中文按子串、英文按词边界；NFC + casefold（前端用 lowercase，casefold 是其超集）。
`notebook` 不能因含 `book` 命中禁词 `book`。匹配保留**原文本 Unicode 区间**——
casefold 会把 `ß` 变成两个字符，直接拿折叠串下标当 `text_range` 会错位，
所以同步维护一张「折叠位 → 原位」映射表。

## 范围

本引擎只做文本禁用词的确定性检查。色差/Logo/AI 标识需要受控媒体证据与已注册
阈值（`32:130`「缺 Logo 原件/阈值时不宣称已校验通过」），当前输入快照不具备，
不在本模块判定，也不把它们标成 `pass`。
"""

from __future__ import annotations

import hashlib
import json
import unicodedata
from collections.abc import Sequence
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

Decision = Literal["allow", "reject", "needs_review"]
CheckStatus = Literal["pass", "fail", "unknown", "not_applicable"]

SCHEMA_VERSION = "safety-review.v1"
RULE_ZH = "banned_words.zh"
RULE_EN = "banned_words.en"
RULE_BV = "brandvault"
RULE_VERSION = "v1"

#: `31:537` violations 每页 ≤100；超出的部分用 cursor 指示，不在本页塞满。
MAX_VIOLATIONS = 100
MAX_MESSAGE = 500


class BannedWords(BaseModel):
    """品牌档案里两组禁用词。空列表是「已注册但无禁词」，不是「规则缺失」。"""

    model_config = ConfigDict(extra="forbid", frozen=True)

    zh: list[str] = Field(default_factory=list)
    en: list[str] = Field(default_factory=list)


class BrandvaultCheckResult(BaseModel):
    """B06：brandvault 同步基础规则检查结果（`66` §2 B06：只能作为规则证据）。

    ``violations`` 是 brandvault 返回的违规说明（安全透传，不回显正文）。
    ``unavailable`` 表示 brandvault 未配置/调用失败——这是需要复核的缺口，
    不是「无违规」，不能把 missing 当 pass。
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    score: str | None = None
    violations: list[str] = Field(default_factory=list)
    unavailable: bool = False


class ReviewInput(BaseModel):
    """一次检查的冻结输入。

    `banned_words=None` 表示**规则不可用**（品牌档案缺失/未授权），这是需要
    复核的缺口，不是「没有禁词」——两者必须区分，否则会把 missing 当 allow。

    `evaluated_at` 由调用方注入，引擎自身不读时钟，保证同一输入字节级可复现。
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    source_ref: str = Field(min_length=1, max_length=512)
    text: str = Field(max_length=8000)
    purpose: str = Field(default="publish", max_length=64)
    brand_id: str | None = Field(default=None, max_length=150)
    banned_words: BannedWords | None = None
    brandvault: BrandvaultCheckResult | None = None
    evaluated_at: str = Field(min_length=1, max_length=64)


class TextRange(BaseModel):
    """`31:537` locator 的 text 判别：原字段 Unicode 标量半开区间。"""

    model_config = ConfigDict(extra="forbid", frozen=True)

    kind: Literal["text"] = "text"
    char_start: int = Field(ge=0)
    char_end: int = Field(ge=0)


class ComplianceCheck(BaseModel):
    """`31:535` 单条规则判定。"""

    model_config = ConfigDict(extra="forbid", frozen=True)

    rule_id: str
    status: CheckStatus
    reason: str = Field(max_length=MAX_MESSAGE)


class ComplianceViolation(BaseModel):
    """`31:537` 单条违规定位。

    `safe_message`/`remediation` 只放安全建议与**品牌自己注册的**禁用词，
    不回显被检查的原始正文（那可能是供应商私有文案）。
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    violation_id: str
    rule_id: str
    target_ref: str
    locator: TextRange
    severity: str
    safe_message: str = Field(max_length=MAX_MESSAGE)
    remediation: str = Field(max_length=MAX_MESSAGE)


class SafetyReviewView(BaseModel):
    """`31:535` 判定结构。字段名逐字对齐契约。"""

    model_config = ConfigDict(extra="forbid", frozen=True)

    schema_version: Literal["safety-review.v1"] = SCHEMA_VERSION
    source_ref: str
    context_hash: str
    rule_refs: list[str]
    evaluated_at: str
    decision_hash: str
    decision: Decision
    compliance_score: str | None = None
    score_method_ref: str | None = None
    checks: list[ComplianceCheck]
    violations: list[ComplianceViolation]
    next_violation_cursor: str | None = None


# ---------------------------------------------------------------------------
# 确定性匹配
# ---------------------------------------------------------------------------


def _fold_with_map(text: str) -> tuple[str, list[int]]:
    """NFC + casefold，并同步保留「折叠位 → 原 Unicode 位」映射。

    为什么：31:535 要 text_range 落在原字段上；casefold 可能一字变多字
    （ß→ss），只在折叠串上取坐标会错位。
    """
    normalized = unicodedata.normalize("NFC", text)
    folded: list[str] = []
    origin: list[int] = []
    for pos, ch in enumerate(normalized):
        piece = ch.casefold()
        folded.append(piece)
        origin.extend([pos] * len(piece))
    return "".join(folded), origin


def _is_word_char(ch: str) -> bool:
    """Unicode 词内字符（`32:130` 的 Unicode 词边界；`_` 沿前端口径算词内）。"""
    return ch.isalnum() or ch == "_"


def _usable(words: Sequence[str]) -> list[str]:
    """去空白、去空串、保序去重。空串会让子串命中恒真，必须挡掉。"""
    out: list[str] = []
    seen: set[str] = set()
    for word in words:
        cleaned = word.strip()
        if not cleaned or cleaned in seen:
            continue
        seen.add(cleaned)
        out.append(cleaned)
    return out


def _find_hits(
    folded: str,
    origin: list[int],
    word: str,
    *,
    word_boundary: bool,
) -> list[tuple[int, int]]:
    """在折叠串上找所有出现位置（含重叠），返回原串的半开区间。"""
    needle = unicodedata.normalize("NFC", word).casefold()
    if not needle:
        return []
    hits: list[tuple[int, int]] = []
    start = 0
    while True:
        idx = folded.find(needle, start)
        if idx < 0:
            break
        end = idx + len(needle)
        if word_boundary:
            before_ok = idx == 0 or not _is_word_char(folded[idx - 1])
            after_ok = end == len(folded) or not _is_word_char(folded[end])
            if before_ok and after_ok:
                hits.append((origin[idx], origin[end - 1] + 1))
        else:
            hits.append((origin[idx], origin[end - 1] + 1))
        start = idx + 1  # 允许同一禁词在相邻位置重叠命中
    return hits


# ---------------------------------------------------------------------------
# 判定
# ---------------------------------------------------------------------------


def _decide(checks: Sequence[ComplianceCheck]) -> Decision:
    """`31:535` 汇聚规则：fail 优先，其次必需 unknown，全 pass 才 allow。"""
    if any(check.status == "fail" for check in checks):
        return "reject"
    if any(check.status == "unknown" for check in checks):
        return "needs_review"
    return "allow"


def _canonical(payload: object) -> str:
    return json.dumps(
        payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    )


def _digest(payload: object) -> str:
    return hashlib.sha256(_canonical(payload).encode("utf-8")).hexdigest()


def evaluate(review: ReviewInput) -> SafetyReviewView:
    """对冻结输入做确定性判定。同一 `review` 必然得到字节级相同的结果。"""
    folded, origin = _fold_with_map(review.text)
    words = review.banned_words
    checks: list[ComplianceCheck] = []
    hits: list[tuple[str, str, int, int]] = []  # (rule_id, word, start, end)

    for rule_id, word_list, boundary in (
        (RULE_ZH, words.zh if words else [], False),
        (RULE_EN, words.en if words else [], True),
    ):
        if words is None:
            checks.append(
                ComplianceCheck(
                    rule_id=rule_id,
                    status="unknown",
                    reason="品牌禁用词规则不可用（缺品牌档案或依赖），不得判为通过",
                )
            )
            continue
        found: list[tuple[str, int, int]] = []
        for word in _usable(word_list):
            found.extend(
                (word, start, end)
                for start, end in _find_hits(folded, origin, word, word_boundary=boundary)
            )
        found.sort(key=lambda item: (item[1], item[2]))
        checks.append(
            ComplianceCheck(
                rule_id=rule_id,
                status="fail" if found else "pass",
                reason=f"命中 {len(found)} 处" if found else "未命中",
            )
        )
        hits.extend((rule_id, word, start, end) for word, start, end in found)

    hits.sort(key=lambda item: (item[2], item[3], item[0]))
    page = hits[:MAX_VIOLATIONS]
    violations = [
        ComplianceViolation(
            violation_id="vio_" + _digest([review.source_ref, rule, start, end])[:16],
            rule_id=rule,
            target_ref=review.source_ref,
            locator=TextRange(char_start=start, char_end=end),
            severity="error",
            safe_message=f"命中品牌禁用词规则 {rule}（{'中文子串' if rule == RULE_ZH else '英文词边界'}）：{word}",
            remediation="请改写文案避开该词，或由品牌管理员调整禁用词规则后重新提交检查",
        )
        for rule, word, start, end in page
    ]

    # B06：brandvault 同步基础规则作为额外证据（66 §2 B06：只能作为规则证据）。
    bv = review.brandvault
    if bv is not None:
        if bv.unavailable:
            checks.append(
                ComplianceCheck(
                    rule_id=RULE_BV, status="unknown",
                    reason="brandvault 基础规则不可用，需人工复核",
                )
            )
        elif bv.violations:
            checks.append(
                ComplianceCheck(
                    rule_id=RULE_BV, status="fail",
                    reason=f"brandvault 命中 {len(bv.violations)} 条",
                )
            )
            for i, msg in enumerate(bv.violations[: MAX_VIOLATIONS - len(violations)]):
                violations.append(
                    ComplianceViolation(
                        violation_id="bv_" + _digest([review.source_ref, RULE_BV, i, msg])[:16],
                        rule_id=RULE_BV,
                        target_ref=review.source_ref,
                        locator=TextRange(char_start=0, char_end=len(review.text)),
                        severity="error",
                        safe_message=f"brandvault 基础规则：{msg[:MAX_MESSAGE]}",
                        remediation="请按 brandvault 提示修改后重新提交检查",
                    )
                )
        else:
            checks.append(
                ComplianceCheck(
                    rule_id=RULE_BV, status="pass", reason="brandvault 基础规则未命中",
                )
            )

    rule_refs = [f"{RULE_ZH}@{RULE_VERSION}", f"{RULE_EN}@{RULE_VERSION}"]
    if bv is not None:
        rule_refs.append(f"{RULE_BV}@{RULE_VERSION}")

    decision = _decide(checks)
    context_hash = _digest(
        {
            "source_ref": review.source_ref,
            "text": unicodedata.normalize("NFC", review.text),
            "purpose": review.purpose,
            "brand_id": review.brand_id,
            "banned": None if words is None else {"zh": words.zh, "en": words.en},
            "brandvault": None if bv is None else bv.model_dump(mode="json"),
        }
    )
    decision_hash = _digest(
        {
            "context_hash": context_hash,
            "evaluated_at": review.evaluated_at,
            "decision": decision,
            "checks": [check.model_dump(mode="json") for check in checks],
            "violations": [v.model_dump(mode="json") for v in violations],
        }
    )
    return SafetyReviewView(
        source_ref=review.source_ref,
        context_hash=context_hash,
        rule_refs=rule_refs,
        evaluated_at=review.evaluated_at,
        decision_hash=decision_hash,
        decision=decision,
        compliance_score=bv.score if (bv is not None and bv.score is not None) else None,
        score_method_ref="brandvault" if (bv is not None and bv.score is not None) else None,
        checks=checks,
        violations=violations,
        next_violation_cursor="2" if len(hits) > MAX_VIOLATIONS else None,
    )
