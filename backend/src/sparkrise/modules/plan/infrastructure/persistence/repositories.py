"""plan 模块仓储（计划 / 内容项 / 剧本版本）。

依据（真实 DDL 反查，2026-12-11）：

| 表 | 唯一键 | 语义 |
| --- | --- | --- |
| ``plan_plan`` | ``(tenant, plan_id)`` | 有软删、有 ``last_run_version`` |
| ``plan_content_item`` | ``(tenant, content_id)`` | **确认三件套** |
| ``plan_script_revision`` | ``(tenant, content_id, version_no)`` | 版本不可变 |

## 三个核心设计

### 1. ``content_item`` 的「确认三件套」

| 字段 | 含义 |
| --- | --- |
| ``current_script_revision_id`` | 当前指向的版本（可能未确认） |
| ``confirmed_script_revision_id`` | **已确认**的版本 |
| ``confirmed_hash`` | 确认时剧本内容的指纹 |
| ``requires_reconfirmation`` | **需要重新确认** |

**为什么需要四者**：

- 用户确认了剧本 → 记 `confirmed_*`
- 之后剧本被改（新版本或同版本内容变动）→ `current` 变了但 `confirmed` 不变
- 此时 `current_hash != confirmed_hash` → 置 `requires_reconfirmation = 1`
- 生产前检查：**`requires_reconfirmation=1` 就必须拒绝**

**若只有 ``confirmed_*``**：剧本改了但用户不知道，直接用旧确认去生产，
产出与用户预期不符——这是最严重的业务事故。

### 2. ``plan`` 的 ``last_run_version``

与 ``asset_parse_task`` 同理：AI 生成计划可能重试，
旧 worker 回写必须被拒。**已在 asset 验证过这个机制的价值，这里复用同一模式。**

### 3. ``script_revision`` 版本不可变

``version_no`` 在同一 ``content_id`` 内从 1 递增。
改剧本 = 插新版本，不改旧版本。

**但 ``content_item.confirmed_hash`` 会在同版本内容被改时失效**——
因为 ``script_revision`` 的 ``script`` 是 ``longtext``，
理论上可以被 UPDATE。所以确认时记 hash，比对时重算。

### 4. 循环外键（与 asset 同构）

```
content_item.current_script_revision_id  ──┐
        ↑                                 │
        └────── script_revision ──────────┘
```

创建顺序：先建 content_item（指针 NULL）→ 建 version → 回填指针。
**写测试脚本时要按这个顺序，否则 1451/1452。**
"""

from __future__ import annotations

import hashlib
import json
import secrets
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import TYPE_CHECKING, Any

from sqlalchemy import text

from sparkrise.common.contracts.errors import (
    ConflictError,
    NotFoundError,
    ReasonCode,
    ValidationError,
)
from sparkrise.common.db import ensure_utc, to_db_naive
from sparkrise.common.db_cas import lock_row
from sparkrise.common.observability.logging import get_logger, log_extra

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

log = get_logger("plan.repo")

#: 计划状态
PLAN_STATUS: frozenset[str] = frozenset(
    {"draft", "generating", "ready", "confirmed", "failed", "archived"}
)

#: 内容项状态
CONTENT_ITEM_STATUS: frozenset[str] = frozenset(
    {"draft", "ready", "confirmed", "in_production", "done", "cancelled"}
)

#: 内容项类型白名单（DDL ``plan_content_item.content_type`` 是受控枚举）。
#: 与 ``api/routes/contents.py:CONTENT_TYPES`` 必须一致
#: （``tests/unit/test_llm_content_persistence.py`` 有一条守卫断言）——
#: 生成链路（worker）与手填链路（HTTP）写同一列，两边枚举漂移会写出
#: HTTP 侧读不出来的行。
PLAN_CONTENT_TYPES: frozenset[str] = frozenset(
    {"video", "image", "article", "audio", "live", "other"}
)

#: 剧本版本状态
SCRIPT_VERSION_STATUS: frozenset[str] = frozenset(
    {"draft", "ready", "confirmed", "superseded"}
)

#: 产品阶段
PRODUCT_STAGES: frozenset[str] = frozenset(
    {"launch", "growth", "mature", "decline"}
)


def _new_id(prefix: str) -> str:
    return f"{prefix}_{secrets.token_hex(12)}"


def _json_out(raw: Any) -> Any:
    if raw is None:
        return None
    if isinstance(raw, (dict, list, int, float, bool)):
        return raw
    if isinstance(raw, (bytes, bytearray)):
        raw = raw.decode("utf-8", "replace")
    if isinstance(raw, str):
        try:
            return json.loads(raw)
        except Exception:  # noqa: BLE001
            return None
    return None


def _j(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def script_fingerprint(title: str, script: str, storyboard: dict | list | None) -> bytes:
    """剧本内容指纹（``BINARY(32)``）。

    **包含标题与分镜**——只算 ``script`` 的话，改标题或改分镜
    不会被识别为「内容变了」，用户确认的就不是当前内容。
    """
    payload = _j({"title": title, "script": script, "storyboard": storyboard or {}})
    return hashlib.sha256(payload.encode("utf-8")).digest()


class ScriptRevisionRepository:
    """剧本版本。**版本不可变**。"""

    async def create(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        workspace_id: str,
        library_id: str,
        business_node_id: str,
        content_id: str,
        title: str,
        script: str,
        storyboard: list | dict | None = None,
        bgm_suggestion: str | None = None,
        cover_suggestion: str | None = None,
        input_payload: dict | None = None,
        source_service: str | None = None,
        source_version_id: str | None = None,
        status: str = "draft",
    ) -> dict:
        """插新版本。``version_no`` 自动 = max + 1。

        ``input_hash`` 是**生成输入**的指纹——用于回答
        「这一版是用什么参数生成的」。
        """
        if status not in SCRIPT_VERSION_STATUS:
            raise ValidationError(
                message=f"非法状态 {status}", reason=ReasonCode.VALIDATION_FAILED
            )
        if not script.strip():
            raise ValidationError(
                message="script 不能为空", reason=ReasonCode.VALIDATION_FAILED
            )
        if len(title) > 512:
            raise ValidationError(
                message="title 超过 512 字符", reason=ReasonCode.VALIDATION_FAILED
            )

        cur = (
            await session.execute(
                text(
                    """
                    SELECT COALESCE(MAX(version_no), 0)
                      FROM plan_script_revision
                     WHERE tenant_id = :t AND content_id = :cid
                    """
                ),
                {"t": tenant_id, "cid": content_id},
            )
        ).scalar_one()

        vno = int(cur) + 1
        rid = _new_id("scr")
        now = datetime.now(UTC)
        await session.execute(
            text(
                """
                INSERT INTO plan_script_revision (
                    script_revision_id, tenant_id, workspace_id, library_id,
                    content_id, version_no, title, script, storyboard,
                    bgm_suggestion, cover_suggestion, input_hash,
                    source_service, source_version_id, confirmed_by, confirmed_at,
                    status, created_at, updated_at, revision, business_node_id
                ) VALUES (
                    :rid, :t, :w, :lib,
                    :cid, :vno, :title, :script, CAST(:sb AS JSON),
                    :bgm, :cover, :ihash,
                    :svc, :sver, NULL, NULL,
                    :status, :now, :now, 1, :node
                )
                """
            ),
            {
                "rid": rid,
                "t": tenant_id,
                "w": workspace_id,
                "lib": library_id,
                "cid": content_id,
                "vno": vno,
                "title": title,
                "script": script,
                "sb": _j(storyboard or {}),
                "bgm": bgm_suggestion,
                "cover": cover_suggestion,
                "ihash": hashlib.sha256(
                    _j(input_payload or {}).encode("utf-8")
                ).digest(),
                "svc": source_service,
                "sver": source_version_id,
                "status": status,
                "now": to_db_naive(now),
                "node": business_node_id,
            },
        )
        return {"script_revision_id": rid, "version_no": vno}

    async def get(
        self, session: AsyncSession, *, tenant_id: str, script_revision_id: str
    ) -> dict | None:
        row = (
            await session.execute(
                text(
                    """
                    SELECT script_revision_id, tenant_id, workspace_id, library_id,
                           content_id, version_no, title, script, storyboard,
                           bgm_suggestion, cover_suggestion, input_hash,
                           source_service, source_version_id, confirmed_by, confirmed_at,
                           status, created_at, updated_at, revision, business_node_id
                      FROM plan_script_revision
                     WHERE tenant_id = :t AND script_revision_id = :rid
                     LIMIT 1
                    """
                ),
                {"t": tenant_id, "rid": script_revision_id},
            )
        ).mappings().first()
        if not row:
            return None
        d = dict(row)
        d["storyboard"] = _json_out(d["storyboard"])
        d["input_hash"] = bytes(d["input_hash"]).hex() if d["input_hash"] else None
        for k in ("created_at", "updated_at", "confirmed_at"):
            d[k] = ensure_utc(d[k])
        return d

    async def list_for_content(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        content_id: str,
        limit: int | None = None,
        after: tuple[int, str] | None = None,
    ) -> list[dict]:
        """列某内容项的修订（**新到旧**，可分页）。

        ## 排序键是 ``version_no`` 而不是 ``created_at``

        修订历史是 v1→v2→v3 的时间线，用户按版本号理解「上一版是哪一版」。
        版本号是同一 ``content_id`` 内递增的业务序号（``uk(tenant, content,
        version_no)``），补录/回退时创建时间可与版本序不一致，按 ``created_at``
        排会让列表错位。

        ``after`` = 上一页最后一行的 ``(version_no, script_revision_id)``。
        **必须带主键消歧**：只按 ``version_no`` 过滤时，万一数据异常出现同号
        两行，翻页会漏行或重复（`31` §1「同一 timestamp 以 ID 消歧」）。
        """
        where = "tenant_id = :t AND content_id = :cid"
        params: dict[str, Any] = {"t": tenant_id, "cid": content_id}
        if after is not None:
            where += (
                " AND (version_no < :after_v"
                " OR (version_no = :after_v AND script_revision_id < :after_i))"
            )
            params["after_v"], params["after_i"] = int(after[0]), after[1]
        sql = (
            "SELECT script_revision_id, version_no, title, status,"
            " confirmed_by, confirmed_at, created_at"
            f"  FROM plan_script_revision WHERE {where}"
            " ORDER BY version_no DESC, script_revision_id DESC"
        )
        if limit is not None:
            sql += " LIMIT :lim"
            params["lim"] = int(limit)
        rows = (await session.execute(text(sql), params)).mappings().all()
        return [
            {
                **dict(r),
                "confirmed_at": ensure_utc(r["confirmed_at"]),
                "created_at": ensure_utc(r["created_at"]),
            }
            for r in rows
        ]


class ContentItemRepository:
    """内容项。**确认三件套**。"""

    async def create(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        workspace_id: str,
        library_id: str,
        business_node_id: str,
        plan_id: str,
        schedule_date: date,
        content_type: str = "other",
        title: str | None = None,
        content_id: str | None = None,
    ) -> dict:
        """建内容项（``current_script_revision_id`` 为 NULL，`26` 指针后置）。

        ``content_id`` 允许调用方给定——**生成链路必须用确定性 ID**
        （``plan_id`` + 序号派生）：worker 重试/重复投递时同一个条目要落到
        同一行，随机 ID 会让"幂等"变成"每次多一条"。手填（HTTP）不传，
        保持随机不透明 ID。
        """
        cid = content_id or _new_id("cnt")
        now = datetime.now(UTC)
        await session.execute(
            text(
                """
                INSERT INTO plan_content_item (
                    tenant_id, workspace_id, content_id, plan_id, library_id,
                    schedule_date, content_type, title, status,
                    created_at, updated_at, revision,
                    current_script_revision_id, confirmed_script_revision_id,
                    confirmed_hash, requires_reconfirmation, deleted_at,
                    business_node_id
                ) VALUES (
                    :t, :w, :cid, :pid, :lib,
                    :sdate, :ctype, :title, 'draft',
                    :now, :now, 1,
                    NULL, NULL,
                    NULL, 0, NULL,
                    :node
                )
                """
            ),
            {
                "t": tenant_id,
                "w": workspace_id,
                "cid": cid,
                "pid": plan_id,
                "lib": library_id,
                "sdate": schedule_date,
                "ctype": content_type,
                "title": title,
                "now": to_db_naive(now),
                "node": business_node_id,
            },
        )
        return {"content_id": cid, "status": "draft"}

    async def set_current_script(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        content_id: str,
        script_revision_id: str,
        expected_revision: int,
        new_content_fingerprint: bytes | None = None,
    ) -> dict:
        """切换当前剧本版本（指针后置的第二步）。

        ## 关键：切换后判断是否需要重新确认

        - 若该内容项**已确认过**（``confirmed_script_revision_id`` 非空）
        - 且新版本的指纹 **不等于** ``confirmed_hash``
        → 置 ``requires_reconfirmation = 1``

        若从未确认过，不需要置位（还没确认，谈不上"重新"）。
        """
        cur = (
            await session.execute(
                text(
                    """
                    SELECT confirmed_script_revision_id, confirmed_hash, revision
                      FROM plan_content_item
                     WHERE tenant_id = :t AND content_id = :cid
                     LIMIT 1
                    """
                ),
                {"t": tenant_id, "cid": content_id},
            )
        ).mappings().first()
        if cur is None:
            raise NotFoundError(message="内容项不存在")

        need_reconfirm = False
        if cur["confirmed_script_revision_id"] is not None and new_content_fingerprint:
            confirmed = bytes(cur["confirmed_hash"]) if cur["confirmed_hash"] else None
            if confirmed != new_content_fingerprint:
                need_reconfirm = True

        now = datetime.now(UTC)
        result = await session.execute(
            text(
                """
                UPDATE plan_content_item
                   SET current_script_revision_id = :srid,
                       requires_reconfirmation = :need,
                       updated_at = :now,
                       revision = revision + 1
                 WHERE tenant_id = :t AND content_id = :cid AND revision = :rev
                """
            ),
            {
                "t": tenant_id,
                "cid": content_id,
                "srid": script_revision_id,
                "need": 1 if need_reconfirm else 0,
                "rev": expected_revision,
                "now": to_db_naive(now),
            },
        )
        if (result.rowcount or 0) != 1:
            raise ConflictError(message="内容项已被修改，请刷新后重试")
        return {"requires_reconfirmation": need_reconfirm}

    async def confirm_script(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        content_id: str,
        confirmed_by: str,
        expected_revision: int,
    ) -> dict:
        """确认当前剧本。

        **校验**：当前指针不能为空（没有剧本就没什么可确认）。

        确认动作做三件事：
        1. 把 `confirmed_script_revision_id` 设为当前指针
        2. 把当前剧本的指纹写入 `confirmed_hash`
        3. 清掉 `requires_reconfirmation`
        """
        row = (
            await session.execute(
                text(
                    """
                    SELECT c.current_script_revision_id, c.revision,
                           s.title, s.script, s.storyboard
                      FROM plan_content_item c
                      LEFT JOIN plan_script_revision s
                        ON s.tenant_id = c.tenant_id
                       AND s.script_revision_id = c.current_script_revision_id
                     WHERE c.tenant_id = :t AND c.content_id = :cid
                     LIMIT 1
                    """
                ),
                {"t": tenant_id, "cid": content_id},
            )
        ).mappings().first()
        if row is None:
            raise NotFoundError(message="内容项不存在")
        if row["current_script_revision_id"] is None:
            raise ValidationError(
                message="当前没有剧本可确认", reason=ReasonCode.VALIDATION_FAILED
            )

        fp = script_fingerprint(
            row["title"] or "", row["script"] or "", _json_out(row["storyboard"])
        )
        now = datetime.now(UTC)
        result = await session.execute(
            text(
                """
                UPDATE plan_content_item
                   SET confirmed_script_revision_id = current_script_revision_id,
                       confirmed_hash = :fp,
                       requires_reconfirmation = 0,
                       status = 'confirmed',
                       updated_at = :now,
                       revision = revision + 1
                 WHERE tenant_id = :t AND content_id = :cid AND revision = :rev
                """
            ),
            {
                "t": tenant_id,
                "cid": content_id,
                "fp": fp,
                "rev": expected_revision,
                "now": to_db_naive(now),
            },
        )
        if (result.rowcount or 0) != 1:
            raise ConflictError(message="内容项已被修改，请刷新后重试")

        log.info(
            "剧本已确认",
            extra=log_extra(event_name="plan.script.confirmed"),
        )
        return {"confirmed": True, "confirmed_hash": fp.hex()}

    async def get(
        self, session: AsyncSession, *, tenant_id: str, content_id: str
    ) -> dict | None:
        row = (
            await session.execute(
                text(
                    """
                    SELECT tenant_id, workspace_id, content_id, plan_id, library_id,
                           schedule_date, content_type, title, status,
                           created_at, updated_at, revision,
                           current_script_revision_id, confirmed_script_revision_id,
                           confirmed_hash, requires_reconfirmation, deleted_at,
                           business_node_id
                      FROM plan_content_item
                     WHERE tenant_id = :t AND content_id = :cid
                     LIMIT 1
                    """
                ),
                {"t": tenant_id, "cid": content_id},
            )
        ).mappings().first()
        if not row:
            return None
        d = dict(row)
        d["confirmed_hash"] = (
            bytes(d["confirmed_hash"]).hex() if d["confirmed_hash"] else None
        )
        for k in ("created_at", "updated_at", "deleted_at"):
            d[k] = ensure_utc(d[k])
        return d

    async def can_produce(
        self, session: AsyncSession, *, tenant_id: str, content_id: str
    ) -> dict:
        """**生产前检查**：能否进入生产。

        三条件缺一不可：
        1. 有当前剧本
        2. 已确认过
        3. **不需要重新确认**（`requires_reconfirmation=0`）

        返回 ``{"ok": bool, "reason": str}``。
        """
        row = (
            await session.execute(
                text(
                    """
                    SELECT current_script_revision_id, confirmed_script_revision_id,
                           requires_reconfirmation, status
                      FROM plan_content_item
                     WHERE tenant_id = :t AND content_id = :cid
                     LIMIT 1
                    """
                ),
                {"t": tenant_id, "cid": content_id},
            )
        ).mappings().first()
        if row is None:
            return {"ok": False, "reason": "content_item_not_found"}
        if row["current_script_revision_id"] is None:
            return {"ok": False, "reason": "no_script"}
        if row["confirmed_script_revision_id"] is None:
            return {"ok": False, "reason": "not_confirmed"}
        if int(row["requires_reconfirmation"]) == 1:
            return {"ok": False, "reason": "requires_reconfirmation"}
        return {"ok": True, "reason": "ok"}

    async def list_by_plan(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        plan_id: str,
        limit: int = 200,
    ) -> list[dict]:
        rows = (
            await session.execute(
                text(
                    """
                    SELECT content_id, schedule_date, content_type, title, status,
                           current_script_revision_id, confirmed_script_revision_id,
                           requires_reconfirmation
                      FROM plan_content_item
                     WHERE tenant_id = :t AND plan_id = :pid AND deleted_at IS NULL
                     ORDER BY schedule_date, content_id
                     LIMIT :lim
                    """
                ),
                {"t": tenant_id, "pid": plan_id, "lim": limit},
            )
        ).mappings().all()
        return [
            {**dict(r), "requires_reconfirmation": int(r["requires_reconfirmation"])}
            for r in rows
        ]


class PlanRepository:
    """营销计划。**有 ``last_run_version`` 防陈旧写入**。"""

    async def create(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        workspace_id: str,
        library_id: str,
        business_node_id: str,
        product_stage: str,
        audience: str,
        plan_period: str,
        scenes: list[str] | None = None,
        selling_points: list[str] | None = None,
        content_style: dict | None = None,
        platforms: list[str] | None = None,
        period_start: date | None = None,
        period_end: date | None = None,
        budget: Decimal | None = None,
        pricing_currency: str | None = None,
        knowledge_ids: list[str] | None = None,
        brand_constraints: str | None = None,
        workflow_run_id: str | None = None,
    ) -> dict:
        """建计划（草稿态）。

        ## 三个校验

        1. ``product_stage`` 白名单
        2. 周期起止顺序（``period_end >= period_start``）
        3. ``budget`` 与 ``pricing_currency`` **成对**（与 asset_product_profile 同规则）
        """
        if product_stage not in PRODUCT_STAGES:
            raise ValidationError(
                message=f"非法 product_stage {product_stage}；允许 {sorted(PRODUCT_STAGES)}",
                reason=ReasonCode.VALIDATION_FAILED,
            )
        if not audience.strip() or len(audience) > 512:
            raise ValidationError(
                message="audience 非法（1-512 字符）",
                reason=ReasonCode.VALIDATION_FAILED,
            )
        if not plan_period.strip() or len(plan_period) > 512:
            raise ValidationError(
                message="plan_period 非法（1-512 字符）",
                reason=ReasonCode.VALIDATION_FAILED,
            )
        if period_start and period_end and period_end < period_start:
            raise ValidationError(
                message="period_end 不能早于 period_start",
                reason=ReasonCode.VALIDATION_FAILED,
            )
        if (budget is None) != (pricing_currency is None):
            raise ValidationError(
                message="budget 与 pricing_currency 必须成对提供",
                reason=ReasonCode.VALIDATION_FAILED,
            )
        if budget is not None and budget < 0:
            raise ValidationError(
                message="budget 不能为负", reason=ReasonCode.VALIDATION_FAILED
            )
        if pricing_currency is not None:
            cur = pricing_currency.strip().upper()
            if len(cur) != 3 or not cur.isalpha():
                raise ValidationError(
                    message="pricing_currency 必须是 3 位 ISO 4217 代码",
                    reason=ReasonCode.VALIDATION_FAILED,
                )
            pricing_currency = cur

        pid = _new_id("pln")
        now = datetime.now(UTC)
        await session.execute(
            text(
                """
                INSERT INTO plan_plan (
                    tenant_id, workspace_id, plan_id, library_id,
                    product_stage, audience, scenes, selling_points,
                    content_style, platforms, plan_period,
                    period_start, period_end, status, budget,
                    activity_mechanism, competitor, priority_products,
                    season_node, brand_constraints, custom_fields, knowledge_ids,
                    suggestion_id, error_code, created_at, updated_at, revision,
                    model_version_id, model_snapshot, workflow_run_id,
                    last_run_version, prompt_version_id, workflow_version_id,
                    input_snapshot, pricing_currency, confirmed_by, confirmed_at,
                    deleted_at, business_node_id
                ) VALUES (
                    :t, :w, :pid, :lib,
                    :pstage, :aud, CAST(:scenes AS JSON), CAST(:sps AS JSON),
                    CAST(:cstyle AS JSON), CAST(:plats AS JSON), :period,
                    :pstart, :pend, 'draft', :budget,
                    NULL, NULL, CAST('[]' AS JSON),
                    NULL, :constraints, CAST('{}' AS JSON), CAST(:kids AS JSON),
                    NULL, NULL, :now, :now, 1,
                    NULL, CAST('{}' AS JSON), :wrid,
                    1, NULL, NULL,
                    CAST('{}' AS JSON), :cur, NULL, NULL,
                    NULL, :node
                )
                """
            ),
            {
                "t": tenant_id,
                "w": workspace_id,
                "pid": pid,
                "lib": library_id,
                "pstage": product_stage,
                "aud": audience,
                "scenes": _j(scenes or []),
                "sps": _j(selling_points or []),
                "cstyle": _j(content_style or {}),
                "plats": _j(platforms or []),
                "period": plan_period,
                "pstart": period_start,
                "pend": period_end,
                "budget": budget,
                "constraints": brand_constraints,
                "kids": _j(knowledge_ids or []),
                "now": to_db_naive(now),
                "wrid": workflow_run_id,
                "cur": pricing_currency,
                "node": business_node_id,
            },
        )
        return {"plan_id": pid, "status": "draft"}

    async def get(
        self, session: AsyncSession, *, tenant_id: str, plan_id: str
    ) -> dict | None:
        row = (
            await session.execute(
                text(
                    """
                    SELECT tenant_id, workspace_id, plan_id, library_id,
                           product_stage, audience, scenes, selling_points,
                           content_style, platforms, plan_period,
                           period_start, period_end, status, budget,
                           activity_mechanism, competitor, priority_products,
                           season_node, brand_constraints, custom_fields, knowledge_ids,
                           suggestion_id, error_code, created_at, updated_at, revision,
                           model_version_id, model_snapshot, workflow_run_id,
                           last_run_version, prompt_version_id, workflow_version_id,
                           input_snapshot, pricing_currency, confirmed_by, confirmed_at,
                           deleted_at, business_node_id
                      FROM plan_plan
                     WHERE tenant_id = :t AND plan_id = :pid
                     LIMIT 1
                    """
                ),
                {"t": tenant_id, "pid": plan_id},
            )
        ).mappings().first()
        if not row:
            return None
        d = dict(row)
        for k in (
            "scenes", "selling_points", "content_style", "platforms",
            "priority_products", "custom_fields", "knowledge_ids",
            "model_snapshot", "input_snapshot",
        ):
            d[k] = _json_out(d[k])
        for k in ("created_at", "updated_at", "confirmed_at", "deleted_at"):
            d[k] = ensure_utc(d[k])
        return d

    async def get_by_run_id(
        self, session: AsyncSession, *, tenant_id: str, run_id: str
    ) -> dict | None:
        """按 ``workflow_run_id`` 取计划（run 派发 → 业务对象的一次解析）。

        ``plan_plan.workflow_run_id`` 在 ``PL-02`` 建 run 的**同一事务**里写入，
        且一个 plan 同时只有一个生成 run（状态机 ``status <> 'generating'``
        是写入条件），所以这是确定解析而不是猜。

        只取派发需要的列（``plan_id`` / ``status``）：执行器把 ``plan_id``
        交给 ``handle_plan``，其余细节由处理器自己按主键重读，
        避免这里读出一份「可能已经过期」的完整快照。
        """
        row = (
            await session.execute(
                text(
                    "SELECT plan_id, status, revision FROM plan_plan"
                    " WHERE tenant_id = :t AND workflow_run_id = :rid"
                    " LIMIT 1"
                ),
                {"t": tenant_id, "rid": run_id},
            )
        ).mappings().first()
        return dict(row) if row else None

    async def lock_for_suggestion_apply(
        self, session: AsyncSession, *, tenant_id: str, plan_id: str
    ) -> dict | None:
        """按行锁定目标计划（供 ``apply_suggestion`` 复核后写入）。

        ``FOR UPDATE`` 走 ``common.db_cas.lock_row``（sqlite 替身会剥掉 FOR UPDATE）。
        锁粒度是**单个 (tenant, plan) 行**：不同计划互不阻塞；锁内不再等其它模块
        ——当前写权已在开本事务之前由 account 端口复核完（先授权、后开事务）。
        """
        return await lock_row(
            session,
            table="plan_plan",
            scope={"tenant_id": tenant_id, "plan_id": plan_id},
        )

    async def apply_suggestion_link(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        plan_id: str,
        expected_revision: int,
        suggestion_id: str,
    ) -> dict:
        """把建议链到目标计划：只写 ``suggestion_id/updated_at/revision``（不新增列）。

        条件带 ``revision = :rev AND deleted_at IS NULL`` 并核对 ``rowcount == 1``：
        即使调用方漏了锁内复核，也不会覆盖已并发的修改或已删除的计划。
        """
        now = datetime.now(UTC)
        result = await session.execute(
            text(
                """
                UPDATE plan_plan
                   SET suggestion_id = :sug,
                       updated_at = :now,
                       revision = revision + 1
                 WHERE tenant_id = :t AND plan_id = :pid
                   AND revision = :rev AND deleted_at IS NULL
                """
            ),
            {
                "t": tenant_id,
                "pid": plan_id,
                "sug": suggestion_id,
                "rev": expected_revision,
                "now": to_db_naive(now),
            },
        )
        if (result.rowcount or 0) != 1:
            raise ConflictError(
                message="计划已被修改或不存在",
                reason=ReasonCode.REVISION_CONFLICT,
            )
        return {
            "plan_id": plan_id,
            "revision": expected_revision + 1,
            "suggestion_id": suggestion_id,
        }

    async def advance_generation(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        plan_id: str,
        expected_revision: int,
        expected_run_version: int,
        status: str | None = None,
        error_code: str | None = None,
    ) -> None:
        """推进生成状态。**``last_run_version`` 防陈旧 worker 回写**。

        与 ``asset_parse_task`` 同构：重试后旧 worker 的回写会被拒。
        """
        if status is not None and status not in PLAN_STATUS:
            raise ValidationError(
                message=f"非法 status {status}", reason=ReasonCode.VALIDATION_FAILED
            )
        sets = ["updated_at = :now", "revision = revision + 1"]
        params: dict[str, Any] = {
            "t": tenant_id,
            "pid": plan_id,
            "rev": expected_revision,
            "rv": expected_run_version,
            "now": to_db_naive(datetime.now(UTC)),
        }
        if status is not None:
            sets.append("status = :status")
            params["status"] = status
        if error_code is not None:
            sets.append("error_code = :ec")
            params["ec"] = error_code

        result = await session.execute(
            text(
                f"""
                UPDATE plan_plan
                   SET {", ".join(sets)}
                 WHERE tenant_id = :t AND plan_id = :pid
                   AND revision = :rev AND last_run_version = :rv
                """
            ),
            params,
        )
        if (result.rowcount or 0) != 1:
            raise ConflictError(
                message="计划已被修改或本次运行已过期（陈旧 worker 回写被拒）"
            )

    async def confirm(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        plan_id: str,
        confirmed_by: str,
        expected_revision: int,
    ) -> None:
        """确认计划。**只有 ready 状态可以确认**。"""
        now = datetime.now(UTC)
        result = await session.execute(
            text(
                """
                UPDATE plan_plan
                   SET status = 'confirmed', confirmed_by = :by,
                       confirmed_at = :now, updated_at = :now,
                       revision = revision + 1
                 WHERE tenant_id = :t AND plan_id = :pid
                   AND revision = :rev AND status = 'ready'
                """
            ),
            {
                "t": tenant_id,
                "pid": plan_id,
                "by": confirmed_by,
                "rev": expected_revision,
                "now": to_db_naive(now),
            },
        )
        if (result.rowcount or 0) != 1:
            raise ConflictError(message="只有 ready 状态的计划可以确认")

    async def soft_delete(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        plan_id: str,
        expected_revision: int,
    ) -> None:
        now = datetime.now(UTC)
        result = await session.execute(
            text(
                """
                UPDATE plan_plan
                   SET deleted_at = :now, status = 'archived',
                       updated_at = :now, revision = revision + 1
                 WHERE tenant_id = :t AND plan_id = :pid
                   AND revision = :rev AND deleted_at IS NULL
                """
            ),
            {
                "t": tenant_id,
                "pid": plan_id,
                "rev": expected_revision,
                "now": to_db_naive(now),
            },
        )
        if (result.rowcount or 0) != 1:
            raise ConflictError(message="计划已被修改或不存在")
