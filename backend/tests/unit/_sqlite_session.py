"""worker 处理器测试用的 sqlite 会话替身。

## 为什么不用 aiosqlite / 真 MySQL

本仓单测没有 MySQL（也没装 ``aiosqlite``）。仓库里已有的做法
（``test_list_pagination_shape.py`` / ``test_asset_list_pagination.py``）是：
把**真实的 SQL 文本**放到 stdlib ``sqlite3`` 上执行——命名参数、
``CAST(x AS JSON)``、``LIMIT``、行构造器比较在两边语义一致，
这样测的是仓储/处理器里那份 SQL，而不是替身自己编的行为。

本文件把那套 harness 抽出来复用，并加了一件 **更有价值** 的事：
**表结构直接从 ``db/ddl-DB-0*.sql`` 转出来**。
如果处理器写了 DDL 里不存在的列，sqlite 会直接报 ``no such column``，
测试立刻红——这比手写一份"我以为的表结构"强得多。

## 转换规则（MySQL → sqlite）

| MySQL | sqlite |
| --- | --- |
| ``VARCHAR(n)`` / ``CHAR(n)`` / ``TEXT`` | ``TEXT`` |
| ``BIGINT UNSIGNED`` / ``INT(n)`` / ``TINYINT(1)`` | ``INTEGER`` |
| ``DECIMAL(p,s)`` | ``NUMERIC`` |
| ``DATETIME(6)`` / ``DATE`` | ``TEXT`` |
| ``JSON`` | ``TEXT`` |
| ``BINARY(32)`` / ``VARBINARY(n)`` | ``BLOB`` |

``CHARACTER SET`` / ``COLLATE`` / ``COMMENT`` / ``KEY`` / ``CONSTRAINT``
全部剥掉——它们在 sqlite 里没有对应物，且与本任务无关。
"""

from __future__ import annotations

import re
import sqlite3
from contextlib import asynccontextmanager
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any, Iterator

BACKEND = Path(__file__).resolve().parents[2]
DB_DIR = BACKEND.parent / "db"
DDL_FILES = ("ddl-DB-01.sql", "ddl-DB-02.sql", "ddl-DB-03.sql", "ddl-DB-04.sql")

#: 不参与建表（约束/索引），直接跳过
_SKIP_PREFIX = (
    "KEY ",
    "UNIQUE KEY",
    "CONSTRAINT",
    "PRIMARY KEY",
    "FULLTEXT",
    "INDEX ",
    "SPATIAL",
    "CHECK ",
)

_TYPE_MAP: tuple[tuple[str, str], ...] = (
    (r"^BIGINT\b", "INTEGER"),
    (r"^INT\b", "INTEGER"),
    (r"^INTEGER\b", "INTEGER"),
    (r"^SMALLINT\b", "INTEGER"),
    (r"^TINYINT\b", "INTEGER"),
    (r"^MEDIUMINT\b", "INTEGER"),
    (r"^DECIMAL\b", "NUMERIC"),
    (r"^NUMERIC\b", "NUMERIC"),
    (r"^FLOAT\b", "REAL"),
    (r"^DOUBLE\b", "REAL"),
    (r"^BINARY\b", "BLOB"),
    (r"^VARBINARY\b", "BLOB"),
    (r"^BLOB\b", "BLOB"),
    (r"^JSON\b", "TEXT"),
    (r"^DATETIME\b", "TEXT"),
    (r"^TIMESTAMP\b", "TEXT"),
    (r"^DATE\b", "TEXT"),
    (r"^TIME\b", "TEXT"),
)


def _ddl_text() -> str:
    parts = []
    for name in DDL_FILES:
        p = DB_DIR / name
        if p.exists():
            parts.append(p.read_text(encoding="utf-8", errors="replace"))
    delta = (DB_DIR / "migrations/66-expand.sql").read_text(encoding="utf-8")
    schema = "\n".join(parts + [delta])
    for table, additions in re.findall(r"ALTER TABLE `(\w+)` ([^;]+);", delta):
        for column in re.findall(r"ADD COLUMN ([^,]+)", additions):
            start = f"CREATE TABLE IF NOT EXISTS `{table}` ("
            schema = schema.replace(start, start + "\n  " + column + ",", 1)
    return schema


_DDL_CACHE: str | None = None


def _ddl() -> str:
    global _DDL_CACHE
    if _DDL_CACHE is None:
        _DDL_CACHE = _ddl_text()
    return _DDL_CACHE


def _strip_column(line: str) -> str | None:
    s = line.strip().rstrip(",")
    if not s or s.startswith(_SKIP_PREFIX):
        return None
    # COMMENT 一定在行尾，且可能含逗号/中文，直接切掉
    s = re.sub(r"\s+COMMENT\s+'.*$", "", s)
    s = re.sub(r"\s+CHARACTER\s+SET\s+\w+", "", s)
    s = re.sub(r"\s+COLLATE\s+\w+", "", s)
    # MySQL 生成列（``GENERATED ALWAYS AS (expr) STORED/VIRTUAL``）：sqlite 3.31+
    # 原生支持同语法，**保留**它（剥掉会让 ``scope_key``/``root_slot`` 恒为 NULL，
    # 依赖它们的查询会静默查空）。表达式里的 MySQL 函数 ``IF()``/``CONCAT()``
    # 由 :meth:`SqliteDB.__init__` 在连接上注册（sqlite 没有内置）。
    m = re.match(r"`(\w+)`\s+(\w+)(\([^)]*\))?(.*)$", s, re.S)
    if not m:
        return None
    col, base_type, _args, rest = m.group(1), m.group(2).upper(), m.group(3), m.group(4)
    sqlite_type = "TEXT"
    for pattern, mapped in _TYPE_MAP:
        if re.match(pattern, base_type):
            sqlite_type = mapped
            break
    rest = rest.replace("UNSIGNED", "").replace(" ZEROFILL", "")
    return f'  "{col}" {sqlite_type}{rest}'.rstrip()


def sqlite_table_ddl(table: str) -> str:
    """从 MySQL DDL 转出 sqlite 建表语句（只保留列与默认值）。"""
    raw = _ddl()
    m = re.search(
        rf"CREATE TABLE IF NOT EXISTS `{table}` \((.*?)\n\) ENGINE",
        raw,
        re.S,
    )
    if m is None:
        raise AssertionError(f"DDL 里找不到表 {table}（db/ddl-DB-0*.sql）")
    columns = []
    for line in m.group(1).split("\n"):
        col = _strip_column(line)
        if col is not None:
            columns.append(col)
    if not columns:
        raise AssertionError(f"表 {table} 没有解析出任何列")
    return f'CREATE TABLE "{table}" (\n' + ",\n".join(columns) + "\n)"


class _Mappings:
    def __init__(self, rows: list[dict[str, Any]]) -> None:
        self._rows = rows

    def first(self) -> dict[str, Any] | None:
        return self._rows[0] if self._rows else None

    def all(self) -> list[dict[str, Any]]:
        return list(self._rows)


class _Result:
    def __init__(self, cursor: sqlite3.Cursor) -> None:
        self.rowcount = cursor.rowcount
        self._rows: list[dict[str, Any]] = []
        if cursor.description:
            names = [d[0] for d in cursor.description]
            self._rows = [
                {n: _decode(v) for n, v in zip(names, row, strict=False)}
                for row in cursor.fetchall()
            ]

    def mappings(self) -> _Mappings:
        return _Mappings(self._rows)

    def first(self) -> dict[str, Any] | None:
        """对应 SQLAlchemy ``Result.first()``。

        仓储里既有 ``.mappings().first()`` 也有 ``.first()``（后者拿 Row 判
        ``is not None``）。替身少这一条时，被测路径会以
        ``AttributeError`` 失败——那是**替身的缺陷**，不是被测代码的，
        所以补上而不是逼生产代码改写法。
        """
        return self._rows[0] if self._rows else None

    def scalar(self) -> Any:
        if not self._rows:
            return None
        return next(iter(self._rows[0].values()))

    def scalar_one(self) -> Any:
        if len(self._rows) != 1:
            raise AssertionError(f"期望恰好 1 行，实际 {len(self._rows)}")
        return next(iter(self._rows[0].values()))

    def fetchall(self) -> list[tuple[Any, ...]]:
        return [tuple(r.values()) for r in self._rows]

    def scalars(self) -> "_Scalars":
        """对应 SQLAlchemy ``Result.scalars()``（取每行第一列）。

        `common/outbox.py::claim_batch` 用 ``.scalars().all()`` 取 id 列表；
        替身少这一条时被测路径会以 ``AttributeError`` 失败——那是**替身的缺陷**，
        不是生产代码的（与 ``first()`` 同一处理原则）。
        """
        return _Scalars([next(iter(r.values())) if r else None for r in self._rows])


class _Scalars:
    """``ScalarResult`` 的最小替身（``all()`` / ``first()``）。"""

    def __init__(self, values: list[Any]) -> None:
        self._values = values

    def all(self) -> list[Any]:
        return list(self._values)

    def first(self) -> Any:
        return self._values[0] if self._values else None


_CAST_JSON_RE = re.compile(r"CAST\(([^()]*?)\s+AS\s+JSON\)", re.I | re.S)
_FOR_UPDATE_RE = re.compile(r"\s+FOR\s+UPDATE\b", re.I)


def _sql_of(stmt: Any) -> str:
    """取 SQL 文本，并把 MySQL 方言的 ``CAST(x AS JSON)`` 换成 ``x``。

    ## 为什么必须换

    sqlite 里 ``CAST('{"a":1}' AS JSON)`` 会按 **NUMERIC 亲和性**解析：
    文本没有数字前缀 → 直接变成 ``0``。于是 JSON 列写进去全是 ``0``，
    ``_json_out`` 读出来是 ``None``——测试会以完全无关的方式失败。

    sqlite 没有 JSON 类型，``TEXT`` 就是它的等价物（与 MySQL JSON 列的
    实际存储一致），所以这里只去掉 CAST，不动表达式。

    ## ``FOR UPDATE`` 同理要去掉

    sqlite 没有行级锁，``SELECT ... FOR UPDATE`` 直接是**语法错误**。
    本 harness 是单连接、同一事务内执行，本来就不存在并发——去掉它得到的
    语义与 MySQL 悲观锁在读-改-写事务里的效果一致（`common/db_cas.lock_row`
    的调用方因此仍可被测到）。
    """
    sql = getattr(stmt, "text", None) or str(stmt)
    sql = _CAST_JSON_RE.sub(r"\1", sql)
    return _FOR_UPDATE_RE.sub("", sql)


def _bind(value: Any) -> Any:
    """把 Python 值转成 sqlite 能存/能比的形式（与入库格式一致）。"""
    if isinstance(value, datetime):
        aware = value if value.tzinfo else value.replace(tzinfo=UTC)
        return aware.astimezone(UTC).replace(tzinfo=None).isoformat()
    if isinstance(value, date):
        # 纯日期列（如 metric_date）：显式转文本。
        # 交给 sqlite3 的默认 date adapter 会触发 Py3.12 的弃用告警。
        return value.isoformat()
    if isinstance(value, Decimal):
        return str(value)
    return value


#: ``DATETIME(6)`` 读回来要还原成 datetime（``ensure_utc`` 需要 .tzinfo）
_DT_RE = re.compile(r"^\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}")


def _decode(value: Any) -> Any:
    """sqlite 存的是 TEXT——把可以确定的类型还原成 Python 值。

    **只还原 DATETIME**（带时刻），不碰 ``YYYY-MM-DD`` 这种纯日期字符串：
    那可能是 ``metric_date``（业务上是 ``date`` 列）也可能是一段文本，
    猜错会掩盖真实 bug。
    """
    if isinstance(value, str) and _DT_RE.match(value):
        try:
            return datetime.fromisoformat(value)
        except ValueError:
            return value
    return value


class SqliteSession:
    """``AsyncSession`` 的最小替身：执行 / commit / rollback / close。"""

    def __init__(self, conn: sqlite3.Connection) -> None:
        self.conn = conn
        self.executed: list[tuple[str, dict[str, Any]]] = []

    async def execute(self, stmt: Any, params: dict[str, Any] | list[dict[str, Any]] | None = None) -> _Result:
        sql = _sql_of(stmt)
        if isinstance(params, list):
            # SQLAlchemy 对 list[dict] 走 executemany；sqlite 侧同样用 executemany 对齐语义
            rows = [{k: _bind(v) for k, v in row.items()} for row in params]
            self.executed.append((sql, rows))  # type: ignore[arg-type]
            return _Result(self.conn.executemany(sql, rows))
        bound = {k: _bind(v) for k, v in (params or {}).items()}
        self.executed.append((sql, bound))
        return _Result(self.conn.execute(sql, bound))

    async def commit(self) -> None:
        self.conn.commit()

    async def rollback(self) -> None:
        self.conn.rollback()

    async def close(self) -> None:
        pass


class SqliteDB:
    """一个内存库 + 会话工厂（供 worker 的 session factory 注入）。"""

    def __init__(self, tables: tuple[str, ...]) -> None:
        self.conn = sqlite3.connect(":memory:")
        self.conn.row_factory = None
        self.conn.isolation_level = None  # 自动提交，CAS 不依赖事务
        # MySQL 生成列表达式里的函数（DDL 原文保留）：CONCAT 语义与 MySQL 一致
        # （任一参数 NULL 则结果 NULL），IF(cond,a,b) 三元；必须 deterministic
        # 才能出现在 sqlite 生成列表达式里。
        self.conn.create_function(
            "CONCAT",
            -1,
            lambda *args: None if any(a is None for a in args) else "".join(str(a) for a in args),
            deterministic=True,
        )
        self.conn.create_function(
            "IF",
            3,
            lambda cond, a, b: a if cond else b,
            deterministic=True,
        )
        # MySQL 的 ``DUAL`` 是虚拟单行表；``common/outbox.py`` 的
        # ``INSERT ... SELECT ... FROM DUAL WHERE NOT EXISTS (...)``
        # （"占位式幂等插入"）依赖它。sqlite 没有，这里补一个真表，
        # 语义等价：1 行 → NOT EXISTS 成立时插入 1 行，否则 0 行。
        self.conn.execute('CREATE TABLE IF NOT EXISTS "DUAL" ("dummy" INTEGER)')
        if not self.conn.execute('SELECT 1 FROM "DUAL"').fetchall():
            self.conn.execute('INSERT INTO "DUAL" ("dummy") VALUES (1)')
        for table in tables:
            self.conn.execute(sqlite_table_ddl(table))
        self.sessions: list[SqliteSession] = []

    # ---- 造数据 ----

    def seed(self, table: str, **values: Any) -> None:
        cols = ", ".join(f'"{c}"' for c in values)
        marks = ", ".join(f":{c}" for c in values)
        self.conn.execute(
            f'INSERT INTO "{table}" ({cols}) VALUES ({marks})',
            {k: _bind(v) for k, v in values.items()},
        )

    def fetch(self, table: str, **where: Any) -> dict[str, Any] | None:
        clause = " AND ".join(f'"{c}" = :{c}' for c in where) or "1=1"
        cur = self.conn.execute(
            f'SELECT * FROM "{table}" WHERE {clause}',
            {k: _bind(v) for k, v in where.items()},
        )
        names = [d[0] for d in cur.description]
        row = cur.fetchone()
        return dict(zip(names, row, strict=False)) if row else None

    def count(self, table: str, **where: Any) -> int:
        clause = " AND ".join(f'"{c}" = :{c}' for c in where) or "1=1"
        cur = self.conn.execute(
            f'SELECT COUNT(*) FROM "{table}" WHERE {clause}',
            {k: _bind(v) for k, v in where.items()},
        )
        return int(cur.fetchone()[0])

    # ---- 会话工厂 ----

    def session_factory(self):
        """返回「无参 → 异步上下文管理器」的工厂（符合 runtime 约定）。"""

        @asynccontextmanager
        async def _cm() -> Iterator[SqliteSession]:
            session = SqliteSession(self.conn)
            self.sessions.append(session)
            yield session

        def factory() -> Any:
            return _cm()

        return factory

    def close(self) -> None:
        self.conn.close()


def now_utc() -> datetime:
    return datetime.now(UTC)
