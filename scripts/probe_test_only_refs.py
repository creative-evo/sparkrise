#!/usr/bin/env python3
"""体检：找出「只在 tests 里被引用、生产代码零调用」的仓储/服务方法。

## 这是体检脚本，**不是闸门**

它**默认不产生红绿**（退出码恒 0），因为「这个方法该不该有生产调用」需要
owner 判断，机器判不了：

- **切片未接线**：本项目当前是「接口先行、执行链路分批接」。大量方法是给下一
  切片准备的（`ChunkRepository.bulk_create`、`ParseTaskRepository.advance`），
  它们零调用是**计划内的**，不是缺陷。
- **真缺陷**：方法存在、被测试证明可用，但生产路径上没人调它 —— 于是「功能
  看起来实现了、客户永远走不到」。已登记的例子：`is_token_revoked`
  （`UE-auth-revoke-01`）、`mark_executed`（`UE-op-exec-01`）、
  `ExportRepository.create_file`（`UE-export-01`）、`mark_paid`（`UE-pay-06`）。

所以本脚本的定位是**清单**：把候选列出来、带上已登记条目，交给人判断。
`--strict` 只给「想在 CI 里卡新增」的场景用，且必须配合 `--since` 才合理
（全量卡会立刻红 40+ 条，红久了就没人看）。

## 为什么范围只到 Repository / Service

全域扫会把**根本不可能**有"调用点"的东西全扫出来，制造噪声：

- FastAPI 路由处理函数由框架按**路径**调用，不是按名字 —— 天然"零调用"；
- `Depends()` 工厂、`getattr`/注册表动态派发、pytest fixture 同名复用同理。

只扫 `infrastructure/persistence/*Repository` 与 `application/*Service` 的公开
`async def`，可以避开上述全部误报源，而这类目标恰好是「测试证明了、生产没接」
的高发区。

## 用法

```bash
python scripts/probe_test_only_refs.py                # 全量清单（退出码 0）
python scripts/probe_test_only_refs.py --since HEAD~5 # 只看这 5 次提交动过的文件
python scripts/probe_test_only_refs.py --strict --since origin/main
                                                      # CI 用：新增即非零退出
```

判据：**`src/` 里除定义行外零引用**，且 `tests/` 里有引用。
"""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "backend" / "src"
TESTS = ROOT / "backend" / "tests"

#: 已登记条目：仅用于**展示**，帮助读者把候选对上台账。
#: 维护方式：新增条目时手动加一行（不自动读台账——脚本不该依赖另一份产物）。
KNOWN: dict[str, str] = {
    "is_token_revoked": "UE-auth-revoke-01",
    "mark_executed": "UE-op-exec-01",
    "create_file": "UE-export-01",
    "mark_paid": "UE-pay-06",
    "settle_points": "UE-pay-02（并入）",
    "push": "UE-notif-01",
    "upsert_from_oidc": "UE-auth-oidc-01",
    "advance": "UE-cap-01（同源，未单独立号）",
    "bulk_create": "UE-cap-01（同源，未单独立号）",
    "validate_integrity": "—",
}

#: 只扫这两个目录层：仓储（持久化边界）与服务（应用层用例入口）
SCOPE_MARKERS = ("/infrastructure/persistence/", "/application/")
CLASS_SUFFIXES = ("Repository", "Service")


def _iter_targets():
    """产出 (文件相对路径, 行号, 类名, 方法名)。"""
    for path in sorted(SRC.rglob("*.py")):
        rel = path.relative_to(ROOT).as_posix()
        if not any(marker in "/" + rel.split("backend/src/", 1)[-1] for marker in SCOPE_MARKERS):
            continue
        current: str | None = None
        for lineno, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
            cls = re.match(r"class (\w+)[(:]", line)
            if cls:
                current = cls.group(1)
                continue
            if line and not line[0].isspace() and not line.startswith(("@", "#", ")", "]")):
                # 回到模块层：后续 def 不再属于任何类
                current = None
            meth = re.match(r"\s+async def (\w+)\(", line)
            if meth and current and current.endswith(CLASS_SUFFIXES):
                name = meth.group(1)
                if not name.startswith("_"):
                    yield rel, lineno, current, name


def _count(texts: dict[Path, str], word: str) -> int:
    pattern = re.compile(r"\b" + re.escape(word) + r"\b")
    return sum(len(pattern.findall(t)) for t in texts.values())


def _changed_files(since: str) -> set[str] | None:
    """``git diff --name-only <since>..HEAD`` 的仓内路径集合；失败返回 None。"""
    try:
        out = subprocess.run(
            ["git", "diff", "--name-only", f"{since}..HEAD", "--", "backend/src"],
            cwd=ROOT,
            capture_output=True,
            text=True,
            check=True,
        ).stdout
    except (subprocess.CalledProcessError, FileNotFoundError):
        print(f"[warn] --since {since} 无法解析（git 不可用或提交不存在），退回全量扫描", file=sys.stderr)
        return None
    return {line.strip() for line in out.splitlines() if line.strip()}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="体检：只在 tests 里被引用、生产零调用的 Repository/Service 方法（默认不失败）"
    )
    parser.add_argument("--since", metavar="COMMIT", help="只报告该提交之后改动过的文件里的方法")
    parser.add_argument(
        "--strict",
        action="store_true",
        help="有候选时以退出码 1 结束（默认恒 0）。请配合 --since 使用，否则会红成一片",
    )
    args = parser.parse_args(argv)

    src_text = {p: p.read_text(encoding="utf-8") for p in SRC.rglob("*.py")}
    test_text = {p: p.read_text(encoding="utf-8") for p in TESTS.rglob("*.py")}

    changed = _changed_files(args.since) if args.since else None

    rows: list[tuple[str, int, str, str, int, int]] = []
    for rel, lineno, cls, name in _iter_targets():
        if changed is not None and rel not in changed:
            continue
        src_refs = _count(src_text, name)
        # 扣除定义本身：定义所在文件里恰好出现一次 `async def <name>(`
        def_count = len(re.findall(r"async def " + re.escape(name) + r"\(", src_text[ROOT / rel]))
        src_refs -= def_count
        test_refs = _count(test_text, name)
        if src_refs <= 0 and test_refs > 0:
            rows.append((rel, lineno, cls, name, src_refs, test_refs))

    rows.sort(key=lambda r: (r[0], r[1]))

    print("体检：src 除定义外零引用 + tests 有引用的方法（**不是闸门**，需 owner 判断）")
    if args.since and changed is not None:
        print(f"范围：{args.since}..HEAD 改动过的文件（{len(changed)} 个）")
    elif args.since:
        # 上一步已经 warn 过；这里明确「本次是全量」，否则行数会让人误以为筛掉了
        print(f"范围：全量（--since {args.since} 无效，未做过滤）")
    print()

    # 列宽按内容算：写死宽度会在长路径上错行（本脚本自己踩过一次）
    labels = [f"{cls}.{name}" for _rel, _ln, cls, name, _s, _t in rows] or ["—"]
    locs = [f"{rel}:{lineno}" for rel, lineno, _c, _n, _s, _t in rows] or ["—"]
    w_label = max(len("方法"), *(len(x) for x in labels))
    w_loc = max(len("位置"), *(len(x) for x in locs))
    header = f"{'方法':<{w_label}}  {'src':>3}  {'tests':>5}  {'位置':<{w_loc}}  已登记条目"
    print(header)
    print("-" * (w_label + w_loc + 30 + len("已登记条目")))
    for rel, lineno, cls, name, src_refs, test_refs in rows:
        print(
            f"{cls + '.' + name:<{w_label}}  {src_refs:>3}  {test_refs:>5}"
            f"  {rel + ':' + str(lineno):<{w_loc}}  {KNOWN.get(name, '—')}"
        )
    print()
    print(f"合计 {len(rows)} 条候选。判定「该不该有生产调用」需要 owner：")
    print("  - 切片未接线（计划内）→ 不需处理")
    print("  - 测试证明可用但生产走不到 → 应立台账条目")

    if args.strict and rows:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
