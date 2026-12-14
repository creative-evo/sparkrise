#!/usr/bin/env python3
"""把 ``deliverables/ledger/`` 的分片合并成主台账（`08-未完成工作与遗留问题台账.md`）。

## 为什么需要这个脚本

主台账曾被多人同时写，一天内发生三次事故（误删他人条目、`39a72ab` 卷走别人
未提交的 §39、`3aa6ca6` 卷走别人的改动）。根因不是「不会 git」，而是
**一份共享文件被并发写**。分片把「共享」变成「私有一份 + 生成产物」：
每人只写 `ledger/<agent>.md`，主台账由本脚本生成，从而物理上不可能互相覆盖。

## 规则（与 ``ledger/README.md`` 一致）

* 每个分片用 ``## <条目号>`` 分隔条目；条目号排序后输出。
* 同一编号出现在两个分片 → **报错退出**（这是本脚本最有价值的功能：
  重号会让「这条待办到底归谁、状态是什么」变成两个答案）。
* 条目号跳号 → 只警告，不阻断（历史遗留号不要求连续）。
* 输出**确定性**：同样的分片输入必须产出逐字节相同的文件（不写时间戳、
  固定排序、固定结尾换行），否则 ``--check`` 无法工作。

## 用法

    python scripts/merge_ledger.py            # 生成主台账
    python scripts/merge_ledger.py --check    # 只校验：主台账是否与分片一致（不一致 exit 1）
    python scripts/merge_ledger.py --out X.md # 输出到别处（不动主台账，便于试跑）

退出码：0 成功/一致；1 `--check` 不一致；2 分片本身有问题（重号等）。
"""

from __future__ import annotations

import argparse
import difflib
import hashlib
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LEDGER_DIR = ROOT / "deliverables" / "ledger"
DEFAULT_MAIN = ROOT / "deliverables" / "08-未完成工作与遗留问题台账.md"

#: 分片文件里，`## ` 开头即条目；非条目标题（如「迁移说明」）排在最后。
ENTRY_PREFIX_ORDER = ("UE", "TD", "RO", "RK")

HEADER = """<!-- 本文件由 scripts/merge_ledger.py 从 deliverables/ledger/ 生成，请勿手工编辑。
     要改条目，请改自己的分片 deliverables/ledger/<agent>.md，然后跑
     `python scripts/merge_ledger.py`；CI 用 `--check` 拦「忘了重新生成」。-->

# 未完成工作与遗留问题台账（生成产物）

条目来源：`deliverables/ledger/*.md`（每人一个文件，只写自己那个）。
历史叙述与尚未迁入分片的历史条目见文末「附录 A」，原样保留、不做解析。

"""


def shard_files() -> list[Path]:
    """所有分片（排除 README 与 _legacy，二者分别是说明与迁移前原文）。"""
    if not LEDGER_DIR.is_dir():
        return []
    # README 是说明；_legacy.md 是「迁移前原文」（由 render() 以附录输出），都不是分片。
    excluded = {"README.md", "_legacy.md"}
    return sorted(p for p in LEDGER_DIR.glob("*.md") if p.name not in excluded)


def split_entries(text: str, source: str) -> list[tuple[str, str]]:
    """把分片切成 ``(条目号, 正文)``；正文含标题行之后的全部内容。"""
    entries: list[tuple[str, str]] = []
    current_id: str | None = None
    current: list[str] = []

    def flush() -> None:
        if current_id is not None:
            entries.append((current_id, "\n".join(current).strip("\n")))

    for line in text.splitlines():
        if line.startswith("## "):
            flush()
            current_id = line[3:].strip()
            current = []
            continue
        if current_id is not None:
            current.append(line)
    flush()
    return [(entry_id, body) for entry_id, body in entries if entry_id != source and entry_id]


def natural_key(entry_id: str) -> tuple:
    """自然序：先按前缀族（UE→TD→RO→RK→其他），再按后缀的「字符串+数字」分块比较。

    这样 `UE-cfg-02` < `UE-cfg-10`（数字按值比），同时 `UE-cfg-02` < `UE-mg04-01`
    < `UE-pay-01`（字母按字典序），与台账里「同族相邻、编号递增」的阅读顺序一致。
    """
    match = re.match(r"^([A-Za-z]+)-?(.*)$", entry_id)
    prefix = (match.group(1).upper() if match else entry_id)
    rest = (match.group(2) if match else "")
    rank = ENTRY_PREFIX_ORDER.index(prefix) if prefix in ENTRY_PREFIX_ORDER else len(ENTRY_PREFIX_ORDER)
    chunks: list[tuple[int, int | str]] = []
    for piece in re.split(r"(\d+)", rest):
        if not piece:
            continue
        chunks.append((0, int(piece)) if piece.isdigit() else (1, piece.lower()))
    return (rank, prefix, tuple(chunks), rest)


def collect() -> tuple[dict[str, tuple[str, str]], list[str]]:
    """返回 ``{条目号: (正文, 来源文件)}`` 与错误列表。"""
    seen: dict[str, tuple[str, str]] = {}
    errors: list[str] = []
    for path in shard_files():
        for entry_id, body in split_entries(path.read_text(encoding="utf-8"), path.stem):
            if entry_id in seen:
                other = seen[entry_id][1]
                errors.append(
                    f"重复条目号 {entry_id}：同时出现在 {other} 与 {path.name}。"
                    " 条目只能有一个来源，请删掉其中一个。"
                )
                continue
            seen[entry_id] = (body, path.name)
    return seen, errors


def warning_gaps(entries: dict[str, tuple[str, str]]) -> list[str]:
    """同类（前缀相同、形如 `UE-12`）编号不连续 → 提示（不阻断）。"""
    warnings: list[str] = []
    buckets: dict[str, list[int]] = {}
    for entry_id in entries:
        match = re.match(r"^([A-Za-z]+)-(\d+)$", entry_id)
        if match:
            buckets.setdefault(match.group(1).upper(), []).append(int(match.group(2)))
    for prefix, numbers in sorted(buckets.items()):
        numbers.sort()
        missing = [n for n in range(numbers[0], numbers[-1] + 1) if n not in numbers]
        if missing:
            warnings.append(
                f"{prefix} 编号不连续：缺 {', '.join(f'{prefix}-{n}' for n in missing)}"
                "（不阻断；历史遗留号允许缺）"
            )
    return warnings


def render(entries: dict[str, tuple[str, str]]) -> str:
    parts = [HEADER.rstrip("\n"), ""]
    for entry_id in sorted(entries, key=natural_key):
        body, source = entries[entry_id]
        parts.append(f"## {entry_id}")
        parts.append("")
        parts.append(body.rstrip("\n"))
        parts.append("")
        parts.append(f"<!-- 来源分片：{source} -->")
        parts.append("")
    legacy = LEDGER_DIR / "_legacy.md"
    if legacy.is_file():
        parts.append("---")
        parts.append("")
        parts.append("## 附录 A：迁移前历史叙述（verbatim，只读）")
        parts.append("")
        parts.append(
            "本节由 `_legacy.md` 原样输出。其中历史条目**尚未逐条迁入分片**；"
            "认领方式见 `deliverables/ledger/README.md` 第 5 条。本附录不参与条目解析，"
            "因此不会触发重号检查。"
        )
        parts.append("")
        parts.append(legacy.read_text(encoding="utf-8").rstrip("\n"))
        parts.append("")
    return "\n".join(parts).rstrip("\n") + "\n"


def body_hash(text: str) -> str:
    return hashlib.sha256(text.strip().encode("utf-8")).hexdigest()[:12]


def _preview(text: str, limit: int = 2) -> str:
    """条目正文的前几行，用于并排对照（人能一眼看出哪边改了）。"""
    lines = [l.strip() for l in text.splitlines() if l.strip()]
    return " / ".join(line[:110] for line in lines[:limit]) or "（空）"


def diff_report(expected: str, actual: str, *, shards_newer: bool = True) -> str:
    """人能看懂的不一致说明：先按条目对比集合与内容，再附 unified diff 兜底。"""
    def parse(text: str) -> dict[str, str]:
        out: dict[str, str] = {}
        cur: str | None = None
        buf: list[str] = []
        for line in text.splitlines():
            if line.startswith("## "):
                if cur is not None:
                    out[cur] = "\n".join(buf)
                cur = line[3:].strip()
                buf = []
            elif cur is not None:
                buf.append(line)
        if cur is not None:
            out[cur] = "\n".join(buf)
        return out

    want, got = parse(expected), parse(actual)
    lines: list[str] = []
    for entry_id in sorted(set(want) - set(got), key=natural_key):
        lines.append(f"条目 {entry_id} 在分片里存在，但主台账缺失")
    for entry_id in sorted(set(got) - set(want), key=natural_key):
        lines.append(
            f"条目 {entry_id} 只在主台账里（分片里没有）：可能有人手工添加，"
            "请改为写自己的分片后重新生成"
        )
    differing = [
        entry_id
        for entry_id in sorted(set(want) & set(got), key=natural_key)
        if body_hash(want[entry_id]) != body_hash(got[entry_id])
    ]
    for entry_id in differing[:5]:
        direction = (
            "分片比主台账新：看起来是「改了分片但忘了重新生成」"
            if shards_newer
            else "主台账比分片新：看起来是「有人手工编辑了主台账」"
        )
        lines.append(f"条目 {entry_id} 的内容不一致 —— {direction}")
        lines.append(f"    分片侧：{_preview(want[entry_id])}")
        lines.append(f"    台账侧：{_preview(got[entry_id])}")
    if len(differing) > 5:
        lines.append(f"...另有 {len(differing) - 5} 条内容不一致")
    if not lines:
        lines.append("条目集合与内容一致；差异仅在生成物外的格式/顺序，请直接重新生成即可")
    unified = list(
        difflib.unified_diff(
            actual.splitlines(), expected.splitlines(),
            fromfile="主台账（当前）", tofile="分片生成结果", lineterm="", n=2,
        )
    )
    if unified:
        lines.append("")
        lines.extend(unified[:80])
        if len(unified) > 80:
            lines.append(f"...（diff 共 {len(unified)} 行，已截断）")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="合并 deliverables/ledger 分片为台账")
    parser.add_argument("--check", action="store_true", help="只校验主台账是否与分片一致")
    parser.add_argument("--out", type=Path, default=None, help="输出路径（默认主台账）")
    parser.add_argument("--main", type=Path, default=None, help="校验时与之比对的文件（默认主台账）")
    args = parser.parse_args(argv)

    if not shard_files():
        print(f"没有找到任何分片：{LEDGER_DIR}", file=sys.stderr)
        return 2

    entries, errors = collect()
    if errors:
        for message in errors:
            print(f"错误：{message}", file=sys.stderr)
        print("未生成主台账（分片有结构问题）。", file=sys.stderr)
        return 2
    for message in warning_gaps(entries):
        print(f"警告：{message}", file=sys.stderr)

    expected = render(entries)
    target = args.out or DEFAULT_MAIN

    if args.check:
        check_target = args.main or DEFAULT_MAIN
        if not check_target.is_file():
            print(f"主台账不存在：{check_target}", file=sys.stderr)
            return 1
        actual = check_target.read_text(encoding="utf-8")
        if "本文件由 scripts/merge_ledger.py" not in actual[:2000]:
            # 迁移前的旧格式：它的 `## N.` 是叙述章节，不是条目。逐条 diff 只会刷屏，
            # 所以这里直接给出「该做什么」，而不是把 800 行全列出来。
            print(
                f"{check_target} 仍是迁移前的旧格式（缺生成头），尚未由分片生成。"
                "\n请先运行 `python scripts/merge_ledger.py` 完成首次生成。",
                file=sys.stderr,
            )
            return 1
        if actual == expected:
            print(f"一致：{check_target}（{len(entries)} 条）")
            return 0
        shards_newer = max(p.stat().st_mtime for p in shard_files()) > check_target.stat().st_mtime
        print(diff_report(expected, actual, shards_newer=shards_newer), file=sys.stderr)
        print(
            "\n主台账与分片不一致：请运行 `python scripts/merge_ledger.py` 重新生成",
            file=sys.stderr,
        )
        return 1

    target.write_text(expected, encoding="utf-8", newline="\n")
    print(f"已生成 {target}（{len(entries)} 条，来自 {len(shard_files())} 个分片）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
