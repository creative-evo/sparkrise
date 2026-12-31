"""仓储通用基类（CAS / 防陈旧写入 / 软删除）。

## 为什么需要它

做到第 5 个模块时，代码里出现了三个**反复重复**的模式：

| 模式 | 出现次数 | 典型代码 |
| --- | --- | --- |
| **CAS 更新** | 几乎每个仓储 | ``WHERE ... AND revision = :rev`` |
| **防陈旧写入** | 3+ | ``WHERE ... AND revision = :rev AND last_run_version = :rv`` |
| **软删除** | 6+ | ``SET deleted_at = :now, revision = revision + 1`` |

每个仓储手写一遍意味着：

1. **漏写 CAS 条件**的风险——某处忘记 ``revision = :rev``，
   就会出现静默的并发覆盖。这类 bug 在测试里几乎发现不了。
2. **条件写错**的风险——``revision = :rev`` 写成 ``revision >= :rev``，
   逻辑看起来差不多，实际失去了乐观锁的作用。
3. 大量重复代码，审阅时容易漏看。

## 设计取舍：为什么是「生成 SQL 的辅助函数」而不是「ORM 基类」

| 方案 | 优点 | 缺点 |
| --- | --- | --- |
| ORM 基类 | 代码最少 | 引入 ORM 会话与懒加载，违背「显式 SQL」原则 |
| 抽象基类 + 模板方法 | 结构清晰 | 每个表字段不同，抽象层次容易过度 |
| **辅助函数**（本方案） | 只消除重复，不隐藏 SQL | 调用方仍需写 SQL，但样板部分被抽走 |

选辅助函数：**SQL 仍然一眼可见**，但容易出错的部分（WHERE 条件、
SET 子句）由函数生成，且函数内部有断言保护。

## 三条不变量

1. ``CAS_UPDATE`` 生成的 WHERE **必须**含 ``revision = :rev``
2. ``CAS_UPDATE`` 生成的 SET **必须**含 ``revision = revision + 1``
3. 返回 ``rowcount != 1`` 时调用方**必须**抛 ConflictError

第 3 条无法由函数强制（它不抛），但提供了 ``require_one()`` 辅助。
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import text

from sparkrise.common.contracts.errors import ConflictError, ReasonCode, ValidationError
from sparkrise.common.db import to_db_naive


@dataclass
class CasSpec:
    """CAS 更新的描述。

    ## 字段说明

    - ``table``：目标表
    - ``scope``：定位条件（如 ``{"tenant_id": ..., "asset_id": ...}``）
    - ``assignments``：要改的列（值由调用方给）
    - ``extra_where``：附加条件（如 ``"deleted_at IS NULL"``、
      ``"status = 'ready'"``、``"last_run_version = :rv"``）
    - ``touch_updated_at``：是否自动写 ``updated_at``
    - ``touch_deleted_at``：是否自动写 ``deleted_at``（软删除用）
    """

    table: str
    scope: dict[str, Any]
    assignments: dict[str, Any] = field(default_factory=dict)
    extra_where: list[str] = field(default_factory=list)
    touch_updated_at: bool = True
    touch_deleted_at: bool = False

    def build(self, *, expected_revision: int) -> tuple[str, dict[str, Any]]:
        """生成 SQL 与参数。

        **自动注入**三样东西：
        - ``revision = revision + 1``（SET）
        - ``updated_at = :__now``（SET，可选）
        - ``revision = :__rev``（WHERE，**不可省略**）
        """
        if not self.table:
            raise ValidationError(
                message="cas table 不能为空", reason=ReasonCode.VALIDATION_FAILED
            )
        if not self.scope:
            # 没有范围条件等于全表更新——这是绝对禁止的
            raise ValidationError(
                message="cas scope 不能为空（禁止无条件更新）",
                reason=ReasonCode.VALIDATION_FAILED,
            )
        if expected_revision < 1:
            raise ValidationError(
                message="expected_revision 必须 >= 1",
                reason=ReasonCode.VALIDATION_FAILED,
            )

        params: dict[str, Any] = {}
        sets: list[str] = []
        wheres: list[str] = []

        for idx, (col, val) in enumerate(self.assignments.items()):
            # 列名允许带反引号（MySQL 保留字如 ``usage`` 必须加），
            # 因此绑定参数名不能用列名拼——反引号会进参数名导致
            # 语法错误。改用序号，稳定且与列名解耦。
            key = f"a{idx}"
            sets.append(f"{col} = :{key}")
            params[key] = val

        # 必须递增 revision
        sets.append("revision = revision + 1")
        if self.touch_deleted_at:
            sets.append("deleted_at = :__now")
        if self.touch_updated_at:
            sets.append("updated_at = :__now")
        if self.touch_updated_at or self.touch_deleted_at:
            params["__now"] = to_db_naive(datetime.now(UTC))

        for col, val in self.scope.items():
            key = f"s_{col}"
            wheres.append(f"{col} = :{key}")
            params[key] = val

        # 必须含 revision 条件
        wheres.append("revision = :__rev")
        params["__rev"] = expected_revision

        wheres.extend(self.extra_where)

        sql = (
            f"UPDATE {self.table} SET {', '.join(sets)} "
            f"WHERE {' AND '.join(wheres)}"
        )
        return sql, params


async def cas_update(
    session: Any,
    spec: CasSpec,
    *,
    expected_revision: int,
    conflict_message: str = "记录已被修改，请刷新后重试",
) -> None:
    """执行 CAS 更新；影响行数 ≠ 1 时抛 ``ConflictError``。

    **为什么必须校验 rowcount**：
    ``rowcount == 0`` 可能是「记录不存在」「revision 不匹配」「附加条件不满足」
    三种情况。对调用方而言都是「你的前提已失效」，应统一让用户刷新重试。
    **静默成功是最危险的**——用户以为改了，实际没改。
    """
    sql, params = spec.build(expected_revision=expected_revision)
    result = await session.execute(text(sql), params)
    if (result.rowcount or 0) != 1:
        raise ConflictError(message=conflict_message)


def stale_guard(*, run_version_field: str = "last_run_version") -> str:
    """生成「防陈旧 worker 写入」的 ``extra_where`` 条件。

    用法::

        spec = CasSpec(
            table="plan_plan",
            scope={"tenant_id": tid, "plan_id": pid},
            assignments={"status": "ready"},
            extra_where=[stale_guard()],   # -> "last_run_version = :rv"
        )
        await cas_update(session, spec, expected_revision=rev)
        # 调用方还需把 rv 放进 params —— 见 cas_update_with_run_version

    这个条件的作用：任务重试后 ``last_run_version`` 会递增，
    旧 worker 的 ``:rv`` 对不上，更新被拒，**避免旧结果覆盖新结果**。

    ## 为什么单独抽出来

    本项目已有 3 张表用这个模式（``asset_parse_task``、``plan_plan``、
    以及后续模块）。抽出来之后新增表只要写一行，不会忘。
    """
    return f"{run_version_field} = :__rv"


async def cas_update_with_run_version(
    session: Any,
    spec: CasSpec,
    *,
    expected_revision: int,
    expected_run_version: int,
    conflict_message: str = "记录已被修改或本次运行已过期（陈旧 worker 回写被拒）",
) -> None:
    """CAS + 防陈旧写入（二合一）。

    等价于把 ``stale_guard()`` 加进 ``extra_where`` 并传 ``__rv`` 参数。
    单独提供这个函数，是因为「两个条件都要」的组合会被反复使用。
    """
    # 不修改调用方传入的 spec（复用同一 spec 会重复追加条件）
    extra = list(spec.extra_where)
    guard = stale_guard()
    if guard not in extra:
        extra.append(guard)
    local_spec = replace(spec, extra_where=extra)
    sql, params = local_spec.build(expected_revision=expected_revision)
    params["__rv"] = expected_run_version
    result = await session.execute(text(sql), params)
    if (result.rowcount or 0) != 1:
        raise ConflictError(message=conflict_message)


async def soft_delete(
    session: Any,
    *,
    table: str,
    scope: dict[str, Any],
    expected_revision: int,
    status_field: str | None = "status",
    deleted_status: str = "archived",
    extra_where: list[str] | None = None,
    conflict_message: str = "记录已被修改或已删除",
) -> None:
    """软删除。

    **额外条件 ``{deleted_col} IS NULL``**：已经删过的记录不该再删一次——
    否则 ``revision`` 会无意义地递增，而 ``deleted_at`` 被覆盖成新时间。

    ``deleted_col`` 从 ``scope`` 里推断不可靠，所以用参数显式给。
    """
    assignments: dict[str, Any] = {}
    if status_field:
        assignments[status_field] = deleted_status
    spec = CasSpec(
        table=table,
        scope=scope,
        assignments=assignments,
        extra_where=["deleted_at IS NULL", *(extra_where or [])],
        touch_deleted_at=True,
    )
    sql, params = spec.build(expected_revision=expected_revision)
    result = await session.execute(text(sql), params)
    if (result.rowcount or 0) != 1:
        raise ConflictError(message=conflict_message)


def require_one(rowcount: int | None, *, message: str) -> None:
    """断言影响行数为 1。

    用于不走 ``cas_update`` 的自定义 UPDATE（如批量推进状态）。
    """
    if (rowcount or 0) != 1:
        raise ConflictError(message=message)


async def lock_row(
    session: Any, *, table: str, scope: dict[str, Any]
) -> dict | None:
    """``SELECT ... FOR UPDATE``（悲观锁）。

    ## 什么时候需要

    大多数场景用 CAS（乐观锁）就够——冲突率低、无死锁、不用长事务。

    但以下场景需要悲观锁：

    - **读-改-写跨多条语句**：如「读余额 → 判断 → 扣减」，
      中间有业务判断，CAS 重试成本高
    - **闭包表维护**：移动子树时要连续删插几十条，事务内不能被插队

    ## 注意

    ``FOR UPDATE`` 必须**在事务内**才有意义。本项目的 ``session_scope()``
    已在事务中，但如果调用方在之前 commit 过，锁会立即释放。
    使用前确认事务边界。
    """
    if not scope:
        raise ValidationError(
            message="lock_row scope 不能为空", reason=ReasonCode.VALIDATION_FAILED
        )
    wheres = []
    params: dict[str, Any] = {}
    for col, val in scope.items():
        wheres.append(f"{col} = :{col}")
        params[col] = val
    row = (
        await session.execute(
            text(f"SELECT * FROM {table} WHERE {' AND '.join(wheres)} FOR UPDATE"),
            params,
        )
    ).mappings().first()
    return dict(row) if row else None
