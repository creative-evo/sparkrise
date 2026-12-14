#!/usr/bin/env python3
"""按外键图自动生成「安全删除顺序」的清理工具。

## 为什么需要它

本项目已 **5 次**因为外键顺序踩到 ``1451 Cannot delete or update a parent row``：

| 场景 | 撞到的约束 |
| --- | --- |
| 清理 account 测试数据 | `account_security_audit.tenant_id → account_tenant` |
| 清理 asset 测试数据 | `asset_asset.current_version_id ⇄ asset_asset_version`（**循环**） |
| 清理分类测试数据 | `asset_category.parent_id → category_id`（**自引用**） |
| 清理层级测试数据 | `business_node.parent_node_id` 自引用 + **生成列唯一键** |
| 清理层级测试数据 | `hierarchy.active_schema_id → schema` |

手写删除顺序每加一个模块都要重踩一遍。**根本解法是从
``information_schema`` 读真实外键图，拓扑排序得出删除顺序。**

## 三个特殊情况的处理

### 1. 自引用外键（``parent_id → id``）

不能靠拓扑排序（节点指向自己）。处理方式：**把该表的删除标记为
"需要按层级逐层删"**，即先删叶子、再删父。

### 2. 循环外键（A ⇄ B）

拓扑排序会检测到环。处理方式：**先 NULL 化其中一个指针列**，
打破环后再按顺序删。

### 3. 生成列参与唯一键（如 ``root_slot``）

不能「把所有 parent 置 NULL」——多个 NULL 会让生成列取值相同、
撞唯一键。所以**禁止对这类表使用批量置 NULL 策略**，
必须逐层删（由 1 的机制覆盖）。

## 用法

::

    # 列出某租户数据的删除顺序（只输出，不执行）
    python tools/db/cleanup_order.py --tenant tnt_xxx

    # 生成可执行 SQL
    python tools/db/cleanup_order.py --tenant tnt_xxx --sql db/cleanup-tnt_xxx.sql

    # 自检：某库的外键图是否有未处理的环
    python tools/db/cleanup_order.py --check
"""

from __future__ import annotations

import argparse
import os
import re
import sys
from collections import defaultdict, deque
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


# ---------------------------------------------------------------------------
# 外键图（从 DDL 静态解析，无需连库）
# ---------------------------------------------------------------------------


@dataclass
class ForeignKey:
    """一条外键。"""

    name: str
    child_table: str
    parent_table: str
    child_columns: tuple[str, ...]
    parent_columns: tuple[str, ...]

    @property
    def is_self_reference(self) -> bool:
        return self.child_table == self.parent_table


@dataclass
class TableInfo:
    """表的外键与特殊列信息。"""

    name: str
    foreign_keys: list[ForeignKey] = field(default_factory=list)
    #: 生成列（不能显式写入，也不能批量置 NULL）
    generated_columns: set[str] = field(default_factory=set)
    #: 参与唯一键的列（用于判断能否安全置 NULL）
    unique_columns: set[str] = field(default_factory=set)
    #: 全部列名（用于判断是否有 tenant_id）
    columns: set[str] = field(default_factory=set)
    #: **可空列**（``NULL`` / ``DEFAULT NULL`` 未声明 NOT NULL）。
    #: 断环时必须校验——把 NOT NULL 列置 NULL 会报 1048。
    nullable_columns: set[str] = field(default_factory=set)

    @property
    def has_tenant_column(self) -> bool:
        """是否有 ``tenant_id`` 列。

        **没有的表是全局数据**（账号、平台操作员、AI 版本定义等），
        不能按租户清理——按 tenant_id 过滤会报 1054。
        """
        return "tenant_id" in self.columns

    @property
    def has_self_reference(self) -> bool:
        return any(fk.is_self_reference for fk in self.foreign_keys)

    @property
    def nullable_pointer_columns(self) -> list[str]:
        """可以作为「断环指针」的可空外键列。

        排除生成列（不能写）与唯一键列（置 NULL 会撞唯一键）。
        """
        out: list[str] = []
        for fk in self.foreign_keys:
            if fk.is_self_reference:
                continue
            for col in fk.child_columns:
                if col in self.generated_columns:
                    continue
                # **必须是可空列**：把 NOT NULL 列置 NULL 会报 1048。
                # 本轮真库验证发现的第二个缺陷：原实现漏了这条，
                # 把 ``account_cash_entry.order_id``（NOT NULL）当成了
                # 可断指针，断环后删除仍失败。
                if col not in self.nullable_columns:
                    continue
                if col in self.unique_columns and len(fk.child_columns) == 1:
                    # 单列且是唯一键的一部分：置 NULL 可能撞唯一键
                    continue
                out.append(col)
        return out


def parse_ddl() -> dict[str, TableInfo]:
    """从 ``db/ddl-DB-0*.sql`` 解析外键图。

    **不连库**——DDL 是权威来源，且解析快（0.1s vs 连库 2s）。
    """
    tables: dict[str, TableInfo] = {}

    for f in sorted((ROOT / "db").glob("ddl-DB-0*.sql")):
        text = f.read_text(encoding="utf-8")

        # 逐表解析
        for m in re.finditer(
            r"CREATE TABLE IF NOT EXISTS `([a-z0-9_]+)` \((.*?)\n\) ENGINE",
            text,
            re.S,
        ):
            tname = m.group(1)
            body = m.group(2)
            info = TableInfo(name=tname)

            # 列名 + 可空性
            # 一行形如：  `col` TYPE ... NOT NULL COMMENT '...'
            # 未出现 NOT NULL 即为可空（DDL 里 NULL 是显式可选写法）
            for cm in re.finditer(
                r"^\s*`([a-z0-9_]+)`\s+([^\n]*)", body, re.M
            ):
                col, rest = cm.group(1), cm.group(2)
                info.columns.add(col)
                # 截到行尾的 COMMENT 之前（COMMENT 文本里可能含 "NOT NULL"）
                decl = rest.split("COMMENT")[0]
                if "NOT NULL" not in decl:
                    info.nullable_columns.add(col)

            # 生成列
            for gm in re.finditer(
                r"^\s*`([a-z0-9_]+)`\s+[^\n]*?GENERATED ALWAYS AS", body, re.M
            ):
                info.generated_columns.add(gm.group(1))

            # 唯一键列
            for um in re.finditer(r"UNIQUE KEY `[a-z0-9_]+` \(([^)]+)\)", body):
                for col in um.group(1).split(","):
                    info.unique_columns.add(col.strip().strip("`"))

            # 外键
            for fm in re.finditer(
                r"CONSTRAINT `([a-z0-9_]+)` FOREIGN KEY \(([^)]+)\) "
                r"REFERENCES `([a-z0-9_]+)` \(([^)]+)\)",
                body,
            ):
                ccols = tuple(
                    c.strip().strip("`") for c in fm.group(2).split(",")
                )
                pcols = tuple(
                    c.strip().strip("`") for c in fm.group(4).split(",")
                )
                info.foreign_keys.append(
                    ForeignKey(
                        name=fm.group(1),
                        child_table=tname,
                        parent_table=fm.group(3),
                        child_columns=ccols,
                        parent_columns=pcols,
                    )
                )
            tables[tname] = info

        # 同文件内的 ALTER TABLE（**循环依赖后置段**）
        # gen_ddl.py 会把环内 FK 移到文件末尾用 ALTER 添加。
        for am in re.finditer(
            r"ALTER TABLE `([a-z0-9_]+)` ADD CONSTRAINT `([a-z0-9_]+)` "
            r"FOREIGN KEY \(([^)]+)\) REFERENCES `([a-z0-9_]+)` \(([^)]+)\)",
            text,
        ):
            child, name, ccols, parent, pcols = (
                am.group(1), am.group(2), am.group(3), am.group(4), am.group(5)
            )
            if child not in tables:
                continue
            existing = {fk.name for fk in tables[child].foreign_keys}
            if name in existing:
                continue
            tables[child].foreign_keys.append(
                ForeignKey(
                    name=name,
                    child_table=child,
                    parent_table=parent,
                    child_columns=tuple(
                        c.strip().strip("`") for c in ccols.split(",")
                    ),
                    parent_columns=tuple(
                        c.strip().strip("`") for c in pcols.split(",")
                    ),
                )
            )

    # 跨批 / 循环后置 FK：都在 ddl-99-finalize.sql 里，
    # 但格式是「包在 IF(...) 的单引号字符串里」的动态 SQL::
    #
    #   SET @sql := IF(@exists = 0, 'ALTER TABLE `x` ADD CONSTRAINT `y`
    #     FOREIGN KEY (`a`) REFERENCES `b` (`c`) ON DELETE ...', 'SELECT 1');
    #
    # 所以正则不能要求行首，也不能要求反引号外无引号。
    fin = ROOT / "db" / "ddl-99-finalize.sql"
    if fin.is_file():
        text = fin.read_text(encoding="utf-8")
        for am in re.finditer(
            r"ALTER TABLE `([a-z0-9_]+)` ADD CONSTRAINT `([a-z0-9_]+)` "
            r"FOREIGN KEY \(([^)]+)\) REFERENCES `([a-z0-9_]+)` \(([^)]+)\)",
            text,
        ):
            child, name, ccols, parent, pcols = (
                am.group(1), am.group(2), am.group(3), am.group(4), am.group(5)
            )
            if child in tables:
                existing = {fk.name for fk in tables[child].foreign_keys}
                if name in existing:
                    continue
                tables[child].foreign_keys.append(
                    ForeignKey(
                        name=name,
                        child_table=child,
                        parent_table=parent,
                        child_columns=tuple(
                            c.strip().strip("`") for c in ccols.split(",")
                        ),
                        parent_columns=tuple(
                            c.strip().strip("`") for c in pcols.split(",")
                        ),
                    )
                )

    return tables


# ---------------------------------------------------------------------------
# 拓扑排序
# ---------------------------------------------------------------------------


@dataclass
class Step:
    """一个清理步骤。"""

    kind: str  # "null_pointer" | "delete_leaves" | "delete"
    table: str
    detail: str = ""
    column: str = ""
    #: ``delete_leaves`` 用的自引用父列名（**不能硬编码 parent_node_id**，
    #: 不同表的父列名不同：account_cash_entry 用 origin_entry_id 等）
    self_ref_column: str = ""
    #: ``delete_leaves`` 用的**父侧列名**（被引用的主键列名）
    self_ref_parent_column: str = ""


def build_cleanup_order(tables: dict[str, TableInfo]) -> tuple[list[Step], list[str]]:
    """生成清理步骤。

    返回 ``(steps, warnings)``。

    ## 算法

    1. 建「父 → 子」邻接表（child 依赖 parent，所以删除时 parent 在后）
    2. 对**非自引用**的边做拓扑排序：先删所有「没有子表的表」（叶子表）
    3. 遇到环：找一条可断的指针列，先 NULL 化，再重排
    4. 自引用的表：标记为「逐层删叶子」
    """
    warnings: list[str] = []
    steps: list[Step] = []

    # 邻接：parent -> {children}
    children: dict[str, set[str]] = defaultdict(set)
    # 依赖：child -> {parents}（不含自引用）
    parents: dict[str, set[str]] = defaultdict(set)

    for tname, info in tables.items():
        for fk in info.foreign_keys:
            if fk.is_self_reference:
                continue
            if fk.parent_table not in tables:
                # 跨模块或未生成的表（如 migration_*），跳过
                continue
            children[fk.parent_table].add(tname)
            parents[tname].add(fk.parent_table)

    # 自引用表需要「逐层删叶子」
    self_ref_tables = {t for t, i in tables.items() if i.has_self_reference}

    # Kahn：入度 = 依赖的父表数
    indeg = {t: len(parents.get(t, set())) for t in tables}
    # 反向：要删 parent，必须先删它的所有 children
    # 所以「可删除」的条件是：没有 children 了
    outdeg = {t: 0 for t in tables}
    for p, ch in children.items():
        outdeg[p] = len(ch)

    ready = deque(sorted(t for t in tables if outdeg[t] == 0))
    deleted: set[str] = set()
    order: list[str] = []

    while ready:
        t = ready.popleft()
        if t in deleted:
            continue
        deleted.add(t)
        order.append(t)
        # 该表被删后，它的父表可能变成叶子
        for p in parents.get(t, set()):
            if p in deleted:
                continue
            outdeg[p] -= 1
            if outdeg[p] == 0:
                ready.append(p)

    # ---- 循环断环：用 SCC 精确找出环，只断环上的表 ----
    #
    # 关键：上一版「随便找一张有指针的表就断」是错的——
    # 可能断掉一张本来能正常排序的表，而真正的环还在。
    #
    # 正确做法：对剩余子图求强连通分量（Tarjan），
    # 只对 **SCC 大小 > 1** 的组断边。
    def _sccs(nodes: list[str]) -> list[list[str]]:
        """Tarjan 强连通分量。边方向：parent -> child（删除顺序上的依赖）。"""
        index_of: dict[str, int] = {}
        low: dict[str, int] = {}
        on_stack: set[str] = set()
        stack: list[str] = []
        result: list[list[str]] = []
        counter = [0]
        node_set = set(nodes)

        def strongconnect(v: str) -> None:
            index_of[v] = low[v] = counter[0]
            counter[0] += 1
            stack.append(v)
            on_stack.add(v)
            # 后继：v 的 children（v 是父，child 依赖 v）
            for w in children.get(v, set()):
                if w not in node_set:
                    continue
                if w not in index_of:
                    strongconnect(w)
                    low[v] = min(low[v], low[w])
                elif w in on_stack:
                    low[v] = min(low[v], index_of[w])
            if low[v] == index_of[v]:
                comp: list[str] = []
                while True:
                    w = stack.pop()
                    on_stack.discard(w)
                    comp.append(w)
                    if w == v:
                        break
                result.append(comp)

        for v in nodes:
            if v not in index_of:
                strongconnect(v)
        return result

    for _round in range(len(tables)):
        done = set(order)
        remaining = [t for t in tables if t not in done]
        if not remaining:
            break
        remaining_set = set(remaining)

        # 继续 Kahn
        local_children: dict[str, set[str]] = defaultdict(set)
        for t in remaining:
            for p in parents.get(t, set()):
                if p in remaining_set and p != t:
                    local_children[p].add(t)
        local_outdeg = {t: len(local_children.get(t, set())) for t in remaining}
        ready = deque(sorted(t for t in remaining if local_outdeg[t] == 0))
        while ready:
            t = ready.popleft()
            if t in done:
                continue
            order.append(t)
            done.add(t)
            for p in parents.get(t, set()):
                if p in done or p not in remaining_set:
                    continue
                local_outdeg[p] -= 1
                if local_outdeg[p] <= 0:
                    ready.append(p)

        done = set(order)
        remaining = [t for t in tables if t not in done]
        if not remaining:
            break

        # 找真环
        comps = _sccs(remaining)
        cycles = [c for c in comps if len(c) > 1]
        if not cycles:
            # 没有环但还剩下（不应发生），直接追加
            order.extend(sorted(remaining))
            break

        # **每个环都要断**，不能只断一个就 break。
        #
        # 本轮真库验证发现的缺陷：``account`` 模块存在**两个环**，
        #   cash_entry ⇄ billing_record （billing_record_id / origin_entry_id）
        #   cash_entry ⇄ recharge_order  （order_id / receipt_entry_id）
        # 旧实现只断第一个环就 break，第二个环仍在，
        # 导致 9 张表连环删除失败（1451）。
        # **断环策略（本轮修正）**：
        #
        # 对环内每张表，把它**指向环内其它表**的可空外键列全部置 NULL。
        # 只断「一条边」是不够的——``cash_entry ⇄ recharge_order`` 这个环里，
        #   - ``cash_entry.order_id`` 是 NOT NULL（不可断）
        #   - ``recharge_order.receipt_entry_id`` 可空
        # 所以必须断 ``recharge_order`` 那一侧，然后才能删 ``cash_entry``，
        # 再删 ``recharge_order``。
        #
        # 旧实现只挑「第一个有可空指针的表」置空**一个**列，且清掉该表
        # 全部父依赖——对 ``cash_entry`` 而言它的父 ``recharge_order``
        # 其实还没断，于是顺序错、删除 1451。
        cut = False
        for comp in cycles:
            comp_set = set(comp)
            broke = False
            for t in sorted(comp):
                for fk in tables[t].foreign_keys:
                    if fk.parent_table not in comp_set:
                        continue
                    for col in fk.child_columns:
                        if col not in tables[t].nullable_columns:
                            continue
                        if col in tables[t].generated_columns:
                            continue
                        steps.append(
                            Step(
                                kind="null_pointer",
                                table=t,
                                column=col,
                                detail=(
                                    f"打破循环外键（{t} -> {fk.parent_table}）："
                                    "先把该指针列置 NULL"
                                ),
                            )
                        )
                        children.get(fk.parent_table, set()).discard(t)
                        parents[t].discard(fk.parent_table)
                        broke = True
            if not broke:
                # 环内两侧都不可空 —— 只能靠「先删子表」的其它方式，
                # 记为警告供人工处理
                warnings.append(
                    f"环内无可断指针（两侧均 NOT NULL）: {sorted(comp)[:3]}"
                )
            else:
                cut = True
        if not cut:
            warnings.append(
                f"环内无可断指针，涉及: {[c[:3] for c in cycles[:2]]}"
            )
            order.extend(sorted(remaining))
            break

    # ---- 补齐：所有表都必须出现在 steps 里 ----
    #
    # 上一版只遍历了 `order`，而被环卡住、或没有出边的表可能漏掉。
    # 「清理脚本漏表」是**最危险**的 bug——数据删不干净，
    # 下次测试又踩到残留数据。
    covered = set(order)
    missing_tables = sorted(set(tables) - covered)
    if missing_tables:
        warnings.append(
            f"{len(missing_tables)} 张表未进入拓扑序，已追加到末尾: "
            f"{missing_tables[:5]}"
        )
        order.extend(missing_tables)

    # 按删除顺序生成步骤（order 是「可删顺序」）
    seen: set[str] = set()
    for t in order:
        if t not in tables or t in seen:
            continue
        seen.add(t)
        if t in self_ref_tables:
            # 找该表自引用外键的**子列名**。
            #
            # 容易踩的坑：复合外键形如
            #   FOREIGN KEY (tenant_id, library_id, parent_node_id)
            #     REFERENCES asset_business_node (tenant_id, library_id, node_id)
            # 第一列 tenant_id 是范围列，**真正的父指针在最后一列**。
            # 同理 account_cash_entry: (tenant_id, origin_entry_id) -> (tenant_id, entry_id)
            # 所以取**最后一列**，而不是第一列。
            self_col = ""
            parent_col = ""
            for fk in tables[t].foreign_keys:
                if fk.is_self_reference and fk.child_columns:
                    self_col = fk.child_columns[-1]
                    parent_col = fk.parent_columns[-1]
                    break
            steps.append(
                Step(
                    kind="delete_leaves",
                    table=t,
                    detail=f"自引用外键（{self_col} → {parent_col}）：需反复删叶子节点",
                    self_ref_column=self_col,
                    self_ref_parent_column=parent_col,
                )
            )
        else:
            steps.append(Step(kind="delete", table=t))

    return steps, warnings


def render_sql(
    steps: list[Step], *, tenant_id: str, tables: dict[str, TableInfo] | None = None
) -> str:
    """生成可执行的清理 SQL。

    **一律按 ``tenant_id`` 过滤**——不给全表 DELETE 的能力，
    避免误删别的租户数据。
    """
    lines = [
        f"-- SparkRise v2 · 清理 tenant={tenant_id} 的数据",
        "--",
        "-- ⚠️ 本文件由 tools/db/cleanup_order.py 生成。",
        "--     顺序由真实外键图拓扑排序得出，**不要手改顺序**。",
        "--",
        f"-- 步骤数：{len(steps)}",
        "",
        "SET NAMES utf8mb4;",
        "USE `sparkrise`;",
        "",
        f"SET @tid := '{tenant_id}';",
        "",
    ]

    skipped_global: list[str] = []
    for i, st in enumerate(steps, 1):
        info = tables.get(st.table)
        if info is not None and not info.has_tenant_column:
            # 全局表：不属于任何租户，不能按 tenant_id 清理
            skipped_global.append(st.table)
            continue
        lines.append(f"-- [{i}] {st.kind}: {st.table}" + (f" — {st.detail}" if st.detail else ""))
        if st.kind == "null_pointer":
            lines.append(
                f"UPDATE `{st.table}` SET `{st.column}` = NULL "
                f"WHERE tenant_id = @tid;"
            )
        elif st.kind == "delete_leaves":
            col = st.self_ref_column
            pcol = st.self_ref_parent_column
            if not col or not pcol:
                lines.append(f"-- ⚠️ {st.table} 未识别自引用列，跳过")
                lines.append("")
                continue
            # 反复删叶子。**用真实父列名**，不能硬编码 parent_node_id
            # （不同表不同：asset_category 用 parent_id，
            #  account_cash_entry 用 origin_entry_id 等）
            # 循环 8 轮覆盖 max_depth=8 的树；更深的树由运维重复执行。
            for _round in range(8):
                lines.append(
                    f"DELETE n FROM `{st.table}` n\n"
                    f" WHERE n.tenant_id = @tid\n"
                    f"   AND NOT EXISTS (\n"
                    f"       SELECT 1 FROM (SELECT * FROM `{st.table}`) c\n"
                    f"        WHERE c.tenant_id = n.tenant_id AND c.`{col}` = n.`{pcol}`\n"
                    f"   );"
                )
        else:
            lines.append(f"DELETE FROM `{st.table}` WHERE tenant_id = @tid;")
        lines.append("")

    if skipped_global:
        lines.append("-- 以下表是**全局数据**（无 tenant_id），不按租户清理：")
        for t in skipped_global:
            lines.append(f"--   {t}")
        lines.append("")

    lines.append(f"SELECT 'cleanup done for {tenant_id}' AS result;")
    return "\n".join(lines)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--tenant", help="要清理的 tenant_id")
    ap.add_argument("--sql", help="输出 SQL 文件路径")
    ap.add_argument("--check", action="store_true", help="只检查外键图是否有环")
    ap.add_argument("--limit", type=int, default=0, help="只显示前 N 步")
    ap.add_argument(
        "--print-all", action="store_true",
        help="打印全部清理步骤（默认只打前 20 步）",
    )
    args = ap.parse_args()

    tables = parse_ddl()
    print(f"解析到 {len(tables)} 张表")

    total_fk = sum(len(i.foreign_keys) for i in tables.values())
    self_ref = [t for t, i in tables.items() if i.has_self_reference]
    cyc_tables = [t for t, i in tables.items() if i.nullable_pointer_columns]

    print(f"外键总数: {total_fk}")
    print(f"自引用表: {len(self_ref)} — {self_ref}")
    print(f"可断环指针表: {len(cyc_tables)}")

    steps, warnings = build_cleanup_order(tables)
    print(f"\n生成 {len(steps)} 个清理步骤")

    if warnings:
        print("\n⚠️ 警告:")
        for w in warnings:
            print("  -", w)

    if args.check:
        return 0 if not warnings else 1

    shown = steps[: args.limit] if args.limit else steps
    # ``--print-all``：打印全部步骤（供端到端验证实际执行整个顺序）
    head = len(shown) if args.print_all else 20
    print(f"\n清理顺序（前 {min(head, len(shown))} 步 / 共 {len(shown)} 步）:")
    for i, st in enumerate(shown[:head], 1):
        print(f"  {i:3}. {st.kind:14} {st.table}")

    if args.tenant:
        sql = render_sql(steps, tenant_id=args.tenant, tables=tables)
        if args.sql:
            out = ROOT / args.sql if not os.path.isabs(args.sql) else Path(args.sql)
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_text(sql, encoding="utf-8")
            print(f"\nSQL 已写入 {out}")
        else:
            print("\n" + sql)

    return 0


if __name__ == "__main__":
    sys.exit(main())
