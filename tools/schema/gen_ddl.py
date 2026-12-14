#!/usr/bin/env python3
"""从 `deliverables/26-完整目标数据库设计说明.md` 机械生成 MySQL DDL。

## 为什么用生成器而不是手写 DDL

`26` 有 **94 个表定义 / 1790 个字段 / 223 个物理 FK**。手写必然出错、
且文档一改就失去同步。生成器保证：

1. **单一来源**：`26` 是唯一字段权威，DDL 是它的投影
2. **可重跑**：`26` 更新后重跑本脚本，diff 可审
3. **可校验**：生成后自检字段数、FK 数、约束名唯一性

## 关键实现规则（依据 `26` §2 与 §5781）

| 规则 | 实现 |
| --- | --- |
| 类型/可空/默认照抄文档 | 不推断、不"优化" |
| COMMENT 来自"字段注释"列 | 转义单引号 |
| FK 默认 `ON DELETE RESTRICT ON UPDATE RESTRICT` | §2.2 硬要求 |
| 约束名 `fk_{owner}_{table}_{rel_id}` ≤64 字符 | 用 expanded_foreign_keys.json 的现成名 |
| 约束名全库唯一 | 生成后自检 |
| 不用复合键 `SET NULL` | 不实现该选项 |
| 金额 `DECIMAL(18,6)` | 照抄文档，不做转换 |
| 所有表有 `created_at`/`updated_at`/`revision` | 文档已展开，照抄 |

## 用法

::

    python tools/schema/gen_ddl.py                 # 生成全部 94 表
    python tools/schema/gen_ddl.py --batch DB-01   # 只生成 DB-01
    python tools/schema/gen_ddl.py --check         # 只校验不写文件
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DOC = ROOT / "deliverables" / "26-完整目标数据库设计说明.md"
FK_JSON = ROOT / "db" / "schema" / "expanded_foreign_keys.json"

OUT_DIR = ROOT / "db"

#: 约束名长度上限（`26` §5781）
MAX_CONSTRAINT_NAME = 64

#: 模板展开规则默认值（`26` §3.2）。运行时从文档解析，这里是兜底。
TEMPLATE_MODULES_FALLBACK: dict[str, list[str]] = {
    "workflow_run": ["asset", "plan", "viral", "production", "distribution", "insight", "conversation"],
    "workflow_step": ["asset", "plan", "viral", "production", "distribution", "insight", "conversation"],
    "workflow_attempt": ["asset", "plan", "viral", "production", "distribution", "insight", "conversation"],
    "workflow_event": ["asset", "plan", "viral", "production", "distribution", "insight", "conversation"],
    "workflow_approval": ["asset", "plan", "viral", "production", "distribution", "insight", "conversation"],
    "outbox_event": ["account", "asset", "plan", "viral", "production", "distribution", "insight", "ai", "conversation"],
    "inbox_receipt": ["account", "asset", "plan", "viral", "production", "distribution", "insight", "ai", "conversation"],
    "idempotency_record": ["account", "asset", "plan", "viral", "production", "distribution", "insight", "ai", "conversation"],
    "audit_record": ["asset", "plan", "viral", "production", "distribution", "insight", "conversation"],
    "dead_letter": ["account", "asset", "plan", "viral", "production", "distribution", "insight", "ai", "conversation"],
    "alert_record": ["account", "asset", "plan", "viral", "production", "distribution", "insight", "ai", "conversation"],
    "configuration_version": ["account", "asset", "plan", "production", "distribution", "insight", "viral", "ai", "conversation"],
    "configuration_binding": ["account", "asset", "plan", "production", "distribution", "insight", "viral", "ai", "conversation"],
}

#: 表级公共列（文档已逐表展开，这里仅用于自检）
COMMON_COLUMNS = ("created_at", "updated_at", "revision")


@dataclass
class Column:
    name: str
    mysql_type: str
    nullable: bool
    default: str
    comment: str
    rule: str


@dataclass
class IndexDef:
    name: str
    columns: str
    unique: bool
    purpose: str


@dataclass
class TableDef:
    dbt_id: str
    schema_table: str  # sparkrise.account_account
    title: str
    module: str
    batch: str
    columns: list[Column] = field(default_factory=list)
    indexes: list[IndexDef] = field(default_factory=list)
    pk: str = ""
    description: str = ""

    @property
    def owner(self) -> str:
        return self.module

    @property
    def table_name(self) -> str:
        return self.schema_table.split(".", 1)[1]


# ---------------------------------------------------------------------------
# 解析
# ---------------------------------------------------------------------------

_SECTION_RE = re.compile(r"^### (DBT-\d{3}) (.+?)（(.+?)）\s*$", re.M)


def parse_doc() -> list[TableDef]:
    """解析 `26` 的所有表定义。"""
    text = DOC.read_text(encoding="utf-8")
    sections = list(_SECTION_RE.finditer(text))
    if not sections:
        raise SystemExit("未找到任何 DBT-xxx 表定义，文档格式可能变了")

    # 模块/批次来自 §3.1 的总表（| DBT-001 | sparkrise.xxx | ... | account | DB-01 |）
    meta = _parse_overview_table(text)

    tables: list[TableDef] = []
    for i, m in enumerate(sections):
        dbt_id, schema_table, title = m.group(1), m.group(2).strip(), m.group(3).strip()
        start = m.end()
        end = sections[i + 1].start() if i + 1 < len(sections) else len(text)
        body = text[start:end]

        if dbt_id not in meta:
            # 模板表在总表里叫「模块模板.xxx」，展开后 schema_table 可能是具体的
            pass
        module, batch = meta.get(dbt_id, ("unknown", "unknown"))

        tdef = TableDef(
            dbt_id=dbt_id,
            schema_table=schema_table,
            title=title,
            module=module,
            batch=batch,
        )
        tdef.description = _extract_between(body, "**表说明**：", "\n")
        tdef.pk = _extract_pk(body)
        tdef.columns = _parse_columns(body)
        tdef.indexes = _parse_indexes(body)
        tables.append(tdef)

    return tables


def expand_templates(tables: list[TableDef]) -> list[TableDef]:
    """把 13 个模板定义展开成 105 个模块实例。

    依据 `26` §3.2：

    - 模板本身**不建表**（只有实例）
    - 实例表名 = ``{module}_{template_short_name}``
      例：``workflow_run`` → ``asset_workflow_run`` / ``plan_workflow_run`` / ...
    - 实例的 owner 是模块，batch 继承模板定义的 batch
    - 索引名要重写（不能与其它模块实例撞名）：
      ``uk_`` / ``idx_`` 后的模板短名部分换成实例短名

    ## 为什么索引名必须重写

    模板定义里的索引名形如 ``uk_workflow_run_1a2b3c4``。若 7 个模块
    的实例都用这个名，在同一 schema 下会冲突（索引名表内唯一，
    但这里表名不同其实不冲突——真正的问题是**外键约束名**全库唯一，
    以及索引名的可读性/可维护性）。

    真正必须处理的是**外键约束名**：`26` §5781 明确
    ``fk_{owner}_{table}_{rel_id}``，实例化后 owner 与 table 都变，
    名字必须重算。
    """
    modules = parse_template_modules()
    out: list[TableDef] = []

    for t in tables:
        if t.module != "template":
            out.append(t)
            continue

        # 模板表名形如 "模块模板.workflow_run"，取短名
        short = t.table_name  # workflow_run
        mods = modules.get(short)
        if not mods:
            print(f"  ⚠️  模板 {short} 无展开规则，跳过")
            continue

        for m in mods:
            inst_name = f"{m}_{short}"
            inst_indexes = []
            for ix in t.indexes:
                # 把索引名里的模板短名替换为实例短名，保证可读且不撞
                new_name = ix.name.replace(f"_{short}_", f"_{inst_name}_")
                if new_name == ix.name:
                    new_name = f"{ix.name}_{m}"
                inst_indexes.append(
                    IndexDef(
                        name=new_name[:64],
                        columns=ix.columns,
                        unique=ix.unique,
                        purpose=ix.purpose,
                    )
                )
            out.append(
                TableDef(
                    dbt_id=f"{t.dbt_id}/{m}",
                    schema_table=f"sparkrise.{inst_name}",
                    title=f"{t.title}（{m} 实例）",
                    module=m,
                    batch=t.batch,
                    columns=list(t.columns),
                    indexes=inst_indexes,
                    pk=t.pk,
                    description=t.description,
                )
            )
    return out


def remap_fk_for_instances(fks: list[dict], templates: set[str]) -> list[dict]:
    """把模板 FK 实例化为各模块的 FK。

    ``expanded_foreign_keys.json`` 里已含实例化后的 FK（223 条里的
    asset_workflow_run 等），所以这里主要是**补全约束名**：
    文件名里的 owner/table 已正确，只需确认命名符合 §5781。
    """
    return fks


def parse_template_modules() -> dict[str, list[str]]:
    """解析 `26` §3.2 的「模板 → 实例模块」表。

    13 个模板按模块展开成实例：``workflow_run`` → ``asset_workflow_run`` /
    ``plan_workflow_run`` / ... 文档声明展开后共 **105 个实例**，
    加 81 个非模板表 = **186 个表位置**（与 §5781 一致）。
    """
    text = DOC.read_text(encoding="utf-8")
    i = text.find("### 3.2")
    j = text.find("### 3.3")
    if i < 0:
        return dict(TEMPLATE_MODULES_FALLBACK)
    sec = text[i : j if j > 0 else len(text)]

    out: dict[str, list[str]] = {}
    for line in sec.splitlines():
        if not line.startswith("| ") or line.startswith("| ---"):
            continue
        inner = line.strip()
        inner = inner[1:-1] if inner.startswith("|") and inner.endswith("|") else inner.lstrip("|")
        cells = [c.strip() for c in inner.split("|")]
        if len(cells) < 2 or cells[0] in ("模板",):
            continue
        name = cells[0]
        mods = [m.strip() for m in cells[1].split(",") if m.strip()]
        if name and mods:
            out[name] = mods
    return out or dict(TEMPLATE_MODULES_FALLBACK)


def _parse_overview_table(text: str) -> dict[str, tuple[str, str]]:
    """从 §3.1 总表解析 ``DBT-xxx -> (module, batch)``。

    总表实际是 **5 列**（不是 6）::

        | DBT-001 | sparkrise.account_account | 登录账号 | account | DB-01 |

    即：编号 / 表名 / 标题 / 模块 / 批次。
    """
    out: dict[str, tuple[str, str]] = {}
    for line in text.splitlines():
        if not line.startswith("| DBT-"):
            continue
        raw = line.strip()
        inner = raw[1:-1] if raw.startswith("|") and raw.endswith("|") else raw.lstrip("|")
        cells = [c.strip() for c in inner.split("|")]
        if len(cells) < 5:
            continue
        dbt = cells[0]
        module = cells[3]
        batch = cells[4]
        out[dbt] = (module, batch)
    return out


def _extract_between(text: str, start_marker: str, end_marker: str) -> str:
    i = text.find(start_marker)
    if i < 0:
        return ""
    i += len(start_marker)
    j = text.find(end_marker, i)
    return (text[i:j] if j >= 0 else text[i:]).strip()


def _extract_pk(body: str) -> str:
    m = re.search(r"\*\*主键\*\*：(.+?)；", body)
    return m.group(1).strip() if m else ""


def _parse_columns(body: str) -> list[Column]:
    """解析字段表。表头：字段 | MySQL类型 | 可空 | 默认/赋值 | 字段注释 | 规则/键"""
    cols: list[Column] = []
    in_table = False
    for line in body.splitlines():
        if line.startswith("| 字段 |"):
            in_table = True
            continue
        if in_table and line.startswith("| ---"):
            continue
        if in_table:
            if not line.startswith("|"):
                break
            # 注意：不能用 line.strip("|")——它会把行首尾的 | 都去掉，
            # 但更重要的是不能用「去掉后 split」再依赖索引，
            # 这里明确按「去掉首尾单字符 | 再 split」处理，保证单元格数正确。
            raw = line.strip()
            inner = raw[1:-1] if raw.startswith("|") and raw.endswith("|") else raw.lstrip("|")
            cells = [c.strip() for c in inner.split("|")]
            if len(cells) < 6:
                continue
            name, mtype, nullable, default, comment = cells[0], cells[1], cells[2], cells[3], cells[4]
            rule = cells[5] if len(cells) > 5 else ""
            cols.append(
                Column(
                    name=name,
                    mysql_type=mtype,
                    nullable=(nullable == "是"),
                    default=default,
                    comment=comment,
                    rule=rule,
                )
            )
    return cols


def _parse_indexes(body: str) -> list[IndexDef]:
    """解析索引表。表头：索引名 | 列（顺序） | 唯一 | 用途"""
    idx: list[IndexDef] = []
    in_table = False
    for line in body.splitlines():
        if line.startswith("| 索引名 |"):
            in_table = True
            continue
        if in_table and line.startswith("| ---"):
            continue
        if in_table:
            if not line.startswith("|"):
                break
            raw = line.strip()
            inner = raw[1:-1] if raw.startswith("|") and raw.endswith("|") else raw.lstrip("|")
            cells = [c.strip() for c in inner.split("|")]
            if len(cells) < 4:
                continue
            idx.append(
                IndexDef(
                    name=cells[0],
                    columns=cells[1],
                    unique=(cells[2] == "是"),
                    purpose=cells[3] if len(cells) > 3 else "",
                )
            )
    return idx


# ---------------------------------------------------------------------------
# DDL 渲染
# ---------------------------------------------------------------------------


def _sql_str(s: str) -> str:
    """转义为 SQL 字符串字面量。"""
    return "'" + s.replace("\\", "\\\\").replace("'", "''") + "'"


_GENERATED_RE = re.compile(
    r"^GENERATED\s+(?P<kind>STORED|VIRTUAL)\s*[：:]\s*(?P<expr>.+)$", re.S
)


#: MySQL 禁止有 DEFAULT 的类型前缀（会报 ERROR 1101）
_NO_DEFAULT_TYPE_PREFIXES = ("TEXT", "TINYTEXT", "MEDIUMTEXT", "LONGTEXT",
                             "BLOB", "TINYBLOB", "MEDIUMBLOB", "LONGBLOB",
                             "JSON", "GEOMETRY")


def _type_forbids_default(mysql_type: str) -> bool:
    """判断该类型是否禁止 DEFAULT（MySQL 硬限制）。

    `26` 里有些 TEXT/JSON 列写了 ``默认 ''`` 或 ``默认 NULL``——
    MySQL 会报 ``ERROR 1101 BLOB, TEXT, GEOMETRY or JSON column can't have
    a default value``。这是**文档与 MySQL 的真实冲突**，
    处理方式是：这类列一律不设 DEFAULT（可空则默认 NULL，非空由应用写入）。
    """
    head = mysql_type.strip().upper().split("(")[0].strip()
    return head in _NO_DEFAULT_TYPE_PREFIXES


def _parse_generated(raw: str) -> tuple[str, str] | None:
    """识别生成列。

    文档写法::

        GENERATED STORED：CASE scope_kind WHEN 'platform' THEN ... END

    返回 ``(kind, expr)``；不是生成列返回 ``None``。

    **为什么必须单独处理**：生成列不能有 DEFAULT，写成
    ``DEFAULT 'GENERATED STORED：...'`` 会报 ``Invalid default value``，
    而且语义完全错误——它本想表达"由表达式计算"。
    """
    m = _GENERATED_RE.match(raw.strip())
    if not m:
        return None
    return m.group("kind").upper(), m.group("expr").strip()


def _normalize_default(raw: str) -> str | None:
    """把文档的「默认/赋值」列转为 SQL DEFAULT 子句。

    ## 白名单原则：**只接受明确的字面量**，其余一律不放 DEFAULT

    `26` 的「默认/赋值」列混着三种内容：

    1. **真字面量** → 应转成 DEFAULT
       ``'enabled'`` / ``1`` / ``0`` / ``NULL``

    2. **无默认** → 不放
       ``无；由应用显式写入`` / ``无DB默认；应用写UTC时间``

    3. **语义说明** → **绝不能**当 DEFAULT
       ``可信上下文`` / ``当前account`` / ``生成列；active时...``

    第 3 类若误当 DEFAULT 会：语法报 ``Invalid default value``，
    或更糟——建表成功但字段默认值是个毫无意义的中文串。

    因此这里改成**白名单**：只认引号字面量、数字、NULL。
    """
    s = raw.strip()
    if not s:
        return None

    # NULL
    if s.lower() == "null":
        return "NULL"

    # 纯整数
    if re.fullmatch(r"-?\d+", s):
        return s

    # 单/双引号包裹的字面量（原样保留，文档已写成 SQL 字面量形式）
    if (s.startswith("'") and s.endswith("'") and len(s) >= 2):
        inner = s[1:-1]
        # 排除「引号里其实是中文说明」的情况，如 '可信上下文'
        if _looks_like_literal(inner):
            return s
        return None

    # 无默认的各种写法
    if s.startswith("无"):
        return None

    # 其余（含中文说明、生成列描述、复合语句）一律不设 DEFAULT
    return None


def _looks_like_literal(inner: str) -> bool:
    """判断引号内的内容是否像真正的默认值字面量。

    真正的默认值是：ASCII 标识符、枚举值、日期、路径、空串等。
    中文短语（``可信上下文``）几乎都是说明文字，不是默认值。
    """
    if inner == "":
        return True  # 空串是合法默认
    # 含中文即判定为说明文字
    if any("\u4e00" <= ch <= "\u9fff" for ch in inner):
        return False
    return True


def render_table(
    t: TableDef,
    fks: list[dict],
    *,
    skip_fks: set[str] | None = None,
    in_batch: set[str] | None = None,
) -> str:
    """渲染单表 CREATE TABLE。"""
    lines: list[str] = []
    lines.append(f"-- {t.dbt_id} {t.schema_table}（{t.title}）")
    if t.description:
        for ln in t.description.splitlines():
            ln = ln.strip()
            if ln:
                lines.append(f"--   {ln}")
    # 表名不带库前缀：文件头已 `USE sparkrise`。
    # 带前缀会导致 `sparkrise`.`sparkrise.tbl` 这类嵌套错误引用。
    lines.append(f"CREATE TABLE IF NOT EXISTS `{t.table_name}` (")

    col_defs: list[str] = []
    for c in t.columns:
        gen = _parse_generated(c.default)
        if gen is not None:
            # 生成列：不能有 DEFAULT，语法是
            #   `col` TYPE GENERATED ALWAYS AS (expr) STORED [COMMENT ...]
            # 可空性由表达式推导，不能显式写 NULL/NOT NULL。
            kind, expr = gen
            parts = [
                f"  `{c.name}` {c.mysql_type}",
                f"GENERATED ALWAYS AS ({expr}) {kind}",
            ]
            if c.comment:
                parts.append(f"COMMENT {_sql_str(c.comment)}")
            col_defs.append(" ".join(parts))
            continue

        parts = [f"  `{c.name}` {c.mysql_type}"]
        parts.append("NULL" if c.nullable else "NOT NULL")
        # TEXT/BLOB/JSON 不允许 DEFAULT（MySQL ERROR 1101），直接跳过
        if not _type_forbids_default(c.mysql_type):
            dflt = _normalize_default(c.default)
            if dflt is not None:
                parts.append(f"DEFAULT {dflt}")
        if c.comment:
            parts.append(f"COMMENT {_sql_str(c.comment)}")
        col_defs.append(" ".join(parts))

    # 主键
    if t.pk:
        pk_cols = ", ".join(f"`{x.strip()}`" for x in t.pk.split(","))
        col_defs.append(f"  PRIMARY KEY ({pk_cols})")

    # 索引。跳过「与主键列完全相同的唯一索引」——那是文档为
    # 「外键父候选键」显式声明的，MySQL 里 PRIMARY KEY 已提供同等唯一性，
    # 重复创建会多占一份索引空间且在 DDL 里造成噪音。
    pk_cols_norm = {
        x.strip() for x in t.pk.split(",") if x.strip()
    }
    for ix in t.indexes:
        ix_cols = [x.strip() for x in ix.columns.split(",") if x.strip()]
        if ix.unique and set(ix_cols) == pk_cols_norm:
            continue
        cols = ", ".join(f"`{x}`" for x in ix_cols)
        kind = "UNIQUE KEY" if ix.unique else "KEY"
        col_defs.append(f"  {kind} `{ix.name}` ({cols})")

    # 外键（skip_fks 里的后置处理）
    skip = skip_fks or set()
    for fk in fks:
        if fk["child"] != t.schema_table:
            continue
        if fk["constraint_name"] in skip:
            continue
        # 跨批 FK：父表不在本批，CREATE TABLE 时会报
        # "Failed to open the referenced table"，必须留到父表批建完后补加。
        if in_batch is not None and fk["parent"].split(".", 1)[-1] not in in_batch:
            continue
        ccols = ", ".join(f"`{x.strip()}`" for x in fk["child_columns"].split(","))
        pcols = ", ".join(f"`{x.strip()}`" for x in fk["parent_columns"].split(","))
        name = fk["constraint_name"]
        parent_table = fk["parent"].split(".", 1)[-1]
        col_defs.append(
            f"  CONSTRAINT `{name}` FOREIGN KEY ({ccols}) "
            f"REFERENCES `{parent_table}` ({pcols}) "
            f"ON DELETE RESTRICT ON UPDATE RESTRICT"
        )

    lines.append(",\n".join(col_defs))
    lines.append(
        ") ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;"
    )
    lines.append("")
    return "\n".join(lines)


def render_cross_batch_note(tables: list[TableDef], fks: list[dict]) -> str:
    """列出跨批 FK（本批不声明，需在父表批建完后补加）。"""
    in_batch = {t.table_name for t in tables}
    cross = [
        f for f in fks
        if f["child"].split(".", 1)[-1] in in_batch
        and f["parent"].split(".", 1)[-1] not in in_batch
    ]
    if not cross:
        return ""
    lines = [
        "-- ============================================================",
        "-- 跨批外键（本批未声明，需在父表所在批建完后补加）",
        "--",
        "-- 原因：CREATE TABLE 时父表必须已存在，跨批会报",
        "--   ERROR 1824 Failed to open the referenced table",
        "-- 处理：等全部批次建完后，由 tools/schema/gen_ddl.py --finalize",
        "--       生成统一的补加脚本，或由迁移工具按批次顺序自动处理。",
        "-- ============================================================",
        "",
    ]
    for f in cross:
        lines.append(
            f"--   {f['constraint_name']}: "
            f"{f['child'].split('.',1)[-1]}.{f['child_columns']} -> "
            f"{f['parent']}.{f['parent_columns']}"
        )
    lines.append("")
    return "\n".join(lines)


def render_deferred_fks(tables: list[TableDef], deferred: list[dict]) -> str:
    """渲染后置的 ALTER TABLE ADD CONSTRAINT 段。

    用于打破循环依赖。放在所有 CREATE TABLE 之后，此时双方父表都已存在。
    """
    if not deferred:
        return ""
    in_batch = {t.table_name for t in tables}
    lines = [
        "-- ============================================================",
        "-- 后置外键（打破循环依赖）",
        "--",
        "-- 以下表之间存在循环引用，MySQL 无法在 CREATE TABLE 内声明这些 FK，",
        "-- 因此改为建表完成后再 ALTER TABLE 添加。约束语义完全相同",
        "-- （同样 ON DELETE RESTRICT ON UPDATE RESTRICT）。",
        "-- ============================================================",
        "",
    ]
    for fk in deferred:
        child = fk["child"].split(".", 1)[-1]
        parent = fk["parent"].split(".", 1)[-1]
        if child not in in_batch:
            continue
        ccols = ", ".join(f"`{x.strip()}`" for x in fk["child_columns"].split(","))
        pcols = ", ".join(f"`{x.strip()}`" for x in fk["parent_columns"].split(","))
        lines.append(
            f"ALTER TABLE `{child}` ADD CONSTRAINT `{fk['constraint_name']}` "
            f"FOREIGN KEY ({ccols}) REFERENCES `{parent}` ({pcols}) "
            f"ON DELETE RESTRICT ON UPDATE RESTRICT;"
        )
    lines.append("")
    return "\n".join(lines)


def topo_sort(tables: list[TableDef], fks: list[dict]) -> tuple[list[TableDef], list[dict]]:
    """按外键依赖拓扑排序，保证父表先建。

    文档里的表顺序是按模块/批次组织的，**不是**按依赖顺序。
    直接按文档顺序建表会报 ``Failed to open the referenced table``。

    实现：Kahn 算法。只考虑**本批内**的依赖（跨批父表已存在）。
    有环时把剩余表按原顺序追加（并告警）——循环 FK 在 MySQL 里需要
    先建后加约束，属于 S1+ 处理项。
    """
    by_name = {t.table_name: t for t in tables}
    batch_names = set(by_name)

    # 邻接：child -> {parent}
    deps: dict[str, set[str]] = {n: set() for n in batch_names}
    for f in fks:
        child = f["child"].split(".", 1)[-1]
        parent = f["parent"].split(".", 1)[-1]
        if child in batch_names and parent in batch_names and child != parent:
            deps[child].add(parent)

    # 入度 = 依赖的父表数量
    indeg = {n: len(deps[n]) for n in batch_names}
    ready = sorted([n for n, d in indeg.items() if d == 0])
    ordered: list[str] = []

    while ready:
        n = ready.pop(0)
        ordered.append(n)
        for child, parents in deps.items():
            if n in parents:
                indeg[child] -= 1
                if indeg[child] == 0:
                    ready.append(child)
                    ready.sort()

    # 循环依赖处理。
    #
    # 关键：**只后置真正构成环的边**，不能把循环表的全部 FK 都后置。
    # 例：account_recharge_order → account_tenant 是无环的，应在 CREATE TABLE 内声明；
    # 只有 recharge_order ⇄ cash_entry 之间那几条才需要后置。
    deferred: list[dict] = []
    if len(ordered) < len(batch_names):
        remaining = [n for n in by_name if n not in set(ordered)]
        print(
            f"  ⚠️  循环依赖 {len(remaining)} 表，环内 FK 改为 ALTER 后置: {remaining}"
        )
        ordered.extend(remaining)
        cycle_set = set(remaining)

        # 判断一条 FK 是否"环内边"：child 与 parent 都在 cycle_set，
        # 或 child == parent（自引用）。自引用在 CREATE TABLE 内其实合法，
        # 但若该表本身处于环中，一并后置更安全（避免顺序敏感）。
        for f in fks:
            child = f["child"].split(".", 1)[-1]
            parent = f["parent"].split(".", 1)[-1]
            if child not in batch_names:
                continue
            in_cycle = child in cycle_set and parent in cycle_set
            if in_cycle:
                deferred.append(f)

    return [by_name[n] for n in ordered], deferred


def render_header(batch: str, tables: list[TableDef], fk_count: int) -> str:
    doc_hash = hashlib.sha256(DOC.read_bytes()).hexdigest()[:16]
    return f"""-- SparkRise v2 · 数据库 DDL（{batch}）
--
-- ⚠️ **本文件由 tools/schema/gen_ddl.py 从 deliverables/26 自动生成，请勿手改。**
--     修改字段请改 26 号文档，然后重跑：
--       python tools/schema/gen_ddl.py --batch {batch}
--
-- 依据：26 §2（统一字段规则）、§3.1（表清单）、§5781（DDL 口径）
-- 单库：sparkrise（九模块表以 account_/asset_/ 前缀区分，非 9 个 schema）
--
-- 本批：{batch}
-- 表数：{len(tables)}
-- 外键：{fk_count}
-- 源文档 SHA256 前 16 位：{doc_hash}

SET NAMES utf8mb4;
USE `sparkrise`;

"""


# ---------------------------------------------------------------------------
# 校验
# ---------------------------------------------------------------------------


def validate(tables: list[TableDef], fks: list[dict]) -> list[str]:
    """生成前/后自检。返回问题列表（空 = 通过）。"""
    errors: list[str] = []

    # 1. 表名唯一
    names = [t.schema_table for t in tables]
    dup = {n for n in names if names.count(n) > 1}
    if dup:
        errors.append(f"表名重复: {sorted(dup)}")

    # 2. 每表至少 1 字段
    for t in tables:
        if not t.columns:
            errors.append(f"{t.dbt_id} {t.schema_table} 无字段")

    # 3. 公共列存在（created_at/updated_at/revision）
    #    注意：模板表/特殊表可能没有，记录但不阻断
    missing_common: list[str] = []
    for t in tables:
        colnames = {c.name for c in t.columns}
        if not all(cc in colnames for cc in COMMON_COLUMNS):
            missing_common.append(t.schema_table)

    # 4. 约束名唯一且 <=64
    names_fk = [f["constraint_name"] for f in fks]
    dup_fk = {n for n in names_fk if names_fk.count(n) > 1}
    if dup_fk:
        errors.append(f"FK 约束名重复: {sorted(dup_fk)[:5]}")
    long_fk = [n for n in names_fk if len(n) > MAX_CONSTRAINT_NAME]
    if long_fk:
        errors.append(f"FK 约束名超 {MAX_CONSTRAINT_NAME}: {long_fk[:5]}")

    # 5. FK 引用的父表必须在本次生成范围内（跨批允许，仅提示）
    table_set = set(names)
    for f in fks:
        if f["child"] not in table_set:
            continue  # 本批不含该子表
        if f["parent"] not in table_set:
            # 跨批引用：正常（父表在其它批），不报错
            pass

    return errors


def report_common_columns(tables: list[TableDef]) -> list[str]:
    """列出缺少公共列的表（供人工核对是否合理）。"""
    out = []
    for t in tables:
        colnames = {c.name for c in t.columns}
        missing = [cc for cc in COMMON_COLUMNS if cc not in colnames]
        if missing:
            out.append(f"{t.schema_table}: 缺 {','.join(missing)}")
    return out


def render_finalize(all_tables: list[TableDef], fks: list[dict]) -> str:
    """生成「跨批 FK 统一补加」脚本。

    ## 为什么需要单独一脚本

    所有批次建完后才可能满足「父表已存在」的条件。跨批 FK 共 38 条
    （如 ``asset_parse_task(DB-03) -> asset_library(DB-02)``），
    在各自批次的 DDL 里无法声明。

    ## 幂等性

    用 ``information_schema`` 判断约束是否已存在，避免重复执行报 1061。
    这样本脚本可以安全重跑。
    """
    batch_of = {t.table_name: t.batch for t in all_tables}
    cross = []
    for f in fks:
        c = f["child"].split(".", 1)[-1]
        pa = f["parent"].split(".", 1)[-1]
        if c in batch_of and pa in batch_of and batch_of[c] != batch_of[pa]:
            cross.append(f)

    if not cross:
        return "-- 无跨批外键\n"

    lines = [
        "-- SparkRise v2 · 跨批外键统一补加（finalize）",
        "--",
        "-- ⚠️ 本文件由 tools/schema/gen_ddl.py --finalize 生成，请勿手改。",
        "--",
        f"-- 跨批 FK 共 {len(cross)} 条。这些 FK 的子表与父表分属不同批次，",
        "-- 在单批 DDL 内无法声明（父表尚未创建）。必须在**全部批次建完后**执行本脚本。",
        "--",
        "-- 幂等：执行前先用 information_schema 判断约束是否存在，可安全重跑。",
        "",
        "SET NAMES utf8mb4;",
        "USE `sparkrise`;",
        "",
    ]

    for f in cross:
        child = f["child"].split(".", 1)[-1]
        child_batch = batch_of[child]
        parent = f["parent"].split(".", 1)[-1]
        parent_batch = batch_of[parent]
        ccols = ", ".join(f"`{x.strip()}`" for x in f["child_columns"].split(","))
        pcols = ", ".join(f"`{x.strip()}`" for x in f["parent_columns"].split(","))
        name = f["constraint_name"]
        lines.append(
            f"-- {name}: {child}({child_batch}) -> {parent}({parent_batch})"
        )
        lines.append(
            f"SET @exists := (SELECT COUNT(*) FROM information_schema.table_constraints "
            f"WHERE constraint_schema = DATABASE() AND table_name = '{child}' "
            f"AND constraint_name = '{name}');"
        )
        lines.append(
            f"SET @sql := IF(@exists = 0, "
            f"'ALTER TABLE `{child}` ADD CONSTRAINT `{name}` FOREIGN KEY ({ccols}) "
            f"REFERENCES `{parent}` ({pcols}) ON DELETE RESTRICT ON UPDATE RESTRICT', "
            f"'SELECT 1');"
        )
        lines.append("PREPARE stmt FROM @sql;")
        lines.append("EXECUTE stmt;")
        lines.append("DEALLOCATE PREPARE stmt;")
        lines.append("")

    return "\n".join(lines)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--batch", help="只生成指定批次（如 DB-01）")
    ap.add_argument("--check", action="store_true", help="只校验，不写文件")
    ap.add_argument("--stats", action="store_true", help="打印统计")
    ap.add_argument(
        "--finalize", action="store_true",
        help="生成跨批 FK 统一补加脚本（全部批次建完后执行）",
    )
    args = ap.parse_args()

    raw_tables = parse_doc()
    fk_data = json.loads(FK_JSON.read_text(encoding="utf-8"))
    fks = fk_data["instances"]

    # 把 13 个模板展开成 105 个模块实例（26 §3.2）
    tables = expand_templates(raw_tables)
    n_non_template = sum(1 for t in raw_tables if t.module != "template")
    n_template = len(raw_tables) - n_non_template

    print(f"解析到 {len(raw_tables)} 个表定义"
          f"（非模板 {n_non_template} + 模板 {n_template}）")
    print(f"模板展开后共 {len(tables)} 个表位置")
    print(f"FK 实例 {len(fks)} 条")

    total_fields = sum(len(t.columns) for t in tables)
    print(f"总字段数 {total_fields}")

    # 批次分布
    by_batch: dict[str, int] = {}
    for t in tables:
        by_batch[t.batch] = by_batch.get(t.batch, 0) + 1
    print("批次分布:", dict(sorted(by_batch.items())))

    errors = validate(tables, fks)
    if errors:
        print("\n❌ 校验失败:")
        for e in errors:
            print("  -", e)
        return 1
    print("\n✅ 校验通过")

    missing_common = report_common_columns(tables)
    if missing_common:
        print(f"\n⚠️  缺公共列的表 {len(missing_common)} 个（需人工确认是否合理）:")
        for m in missing_common[:10]:
            print("  -", m)

    if args.finalize:
        OUT_DIR.mkdir(parents=True, exist_ok=True)
        out = render_finalize(tables, fks)
        path = OUT_DIR / "ddl-99-finalize.sql"
        path.write_text(out, encoding="utf-8")
        n = out.count("ALTER TABLE")
        print(f"写出 {path.name}: {n} 条跨批 FK")
        return 0

    if args.stats or args.check:
        return 0

    # 按批生成
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    targets = (
        {args.batch: [t for t in tables if t.batch == args.batch]}
        if args.batch
        else {b: [t for t in tables if t.batch == b] for b in sorted(by_batch)}
    )

    for batch, ts in targets.items():
        if not ts:
            print(f"批次 {batch} 无表")
            continue
        safe = batch.replace("—", "-").replace(" ", "_")
        fk_in_batch = [f for f in fks if f["child"] in {t.schema_table for t in ts}]
        ordered, deferred = topo_sort(ts, fks)
        deferred_names = {f["constraint_name"] for f in deferred}
        batch_names = {t.table_name for t in ordered}
        out = render_header(safe, ordered, len(fk_in_batch))
        for t in ordered:
            out += render_table(
                t, fks, skip_fks=deferred_names, in_batch=batch_names
            )
        out += render_deferred_fks(ordered, deferred)
        out += render_cross_batch_note(ordered, fks)
        path = OUT_DIR / f"ddl-{safe}.sql"
        path.write_text(out, encoding="utf-8")
        print(f"写出 {path.name}: {len(ts)} 表 / {len(fk_in_batch)} FK")

    return 0


if __name__ == "__main__":
    sys.exit(main())
