"""asset 处理仓储（解析任务 / 分块 / 索引版本）。

依据（真实 DDL 反查，2026-12-11）：

| 表 | 唯一键 | 语义 |
| --- | --- | --- |
| ``asset_parse_task`` | ``(tenant, parse_id)`` | 一素材一版本可多个解析任务 |
| ``asset_chunk`` | ``(tenant, index_version_id, point_id)`` | **点位只在索引版本内唯一** |
| ``asset_index_version`` | ``(tenant, scope_key, index_kind, active_alias)`` | **一作用域一类型一活跃别名** |

## 三个核心设计意图

### 1. ``parse_task`` 的「双层状态」

| 字段 | 含义 |
| --- | --- |
| ``status`` | 整体状态（parsing/ready/failed） |
| ``stage`` | 当前阶段（queued/transcribing/chunking/indexing） |

**为什么要分开**：状态是给用户看的（"解析完了吗"），
阶段是给运维看的（"卡在哪一步"）。
只有一个字段会导致「失败时不知道失败在解析还是索引」。

### 2. ``parse_task.last_run_version`` —— 防陈旧写入

配合 ``workflow_run``，用来判断「这个任务的回写是否来自当前运行」。

**场景**：任务重试后，第 1 次运行的 worker 才回来写结果。
若不校验 ``last_run_version``，旧结果会覆盖新结果——
这是分布式任务最常见的 bug 之一。

### 3. ``chunk.point_id`` 的唯一键含 ``index_version_id``

**含义**：``point_id`` 是向量库里的点位标识，只在**某个索引版本内**唯一。

为什么这样设计：
- 蓝绿索引切换时，新旧版本共存，同一点位 id 在两边都可能存在
- 若唯一键只有 ``(tenant, point_id)``，切换时会冲突

### 4. ``index_version`` 的别名/物理集合分离

| 字段 | 含义 | 用途 |
| --- | --- | --- |
| ``collection_alias`` | 稳定别名（如 ``items_v1``） | 应用只认这个 |
| ``physical_collection`` | 实际集合名（如 ``items_v1_20261211``） | 可随时换 |

**这是蓝绿部署的关键**：换索引时只改 alias 的指向，
应用代码不用动、不用重启。
"""

from __future__ import annotations

import hashlib
import json
import secrets
from datetime import UTC, datetime, timedelta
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
from sparkrise.common.observability.logging import get_logger, log_extra

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

log = get_logger("asset.parse")

#: 解析任务状态
PARSE_STATUS: frozenset[str] = frozenset({"parsing", "ready", "failed"})

#: 解析阶段（顺序即流水线）
PARSE_STAGES: tuple[str, ...] = (
    "queued",
    "transcribing",
    "chunking",
    "indexing",
    "done",
)

#: 索引状态
INDEX_STATUS: frozenset[str] = frozenset(
    {"pending", "indexing", "ready", "failed", "stale"}
)

#: 索引版本状态
INDEX_VERSION_STATUS: frozenset[str] = frozenset(
    {"building", "active", "retired", "failed"}
)

#: 分块来源类型
CHUNK_SOURCE_TYPES: frozenset[str] = frozenset(
    {"asset", "knowledge", "artifact"}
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


def chunk_fingerprint(text_content: str, point_id: str) -> bytes:
    """分块内容指纹（``BINARY(32)``）。

    包含 ``point_id`` 与正文：同一点位正文变了 → hash 变 → 可识别
    "索引内容与源不一致"的情况（``index_status=stale``）。
    """
    payload = f"{point_id}\x00{text_content}"
    return hashlib.sha256(payload.encode("utf-8")).digest()


# 工作流运行（`26` DBT-041）的仓储**只有一份**：
# ``sparkrise.common.workflow.WorkflowRunRepository``。
#
# 本文件早期另有一份同名实现，直接 ``INSERT ... status='queued'``，
# 不经过 ``transition()``、不写 ``RunStateChanged`` Outbox 事件——
# 用它建的 run 永远不会被 ``common/run_dispatch.py`` 领取，于是 AS-16
# 的 202 之后一路空转。该实现已删除，调用方改用 common 那份
# （``tests/unit/test_workflow_run_entry.py`` 会拦住任何回退）。

class ParseTaskRepository:
    """解析任务。**``last_run_version`` 防陈旧写入**。"""

    async def create(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        workspace_id: str,
        library_id: str,
        business_node_id: str,
        asset_id: str,
        asset_version_id: str,
        workflow_run_id: str,
        last_run_version: int = 1,
        points_reservation_id: str | None = None,
        points_reserved: int | None = None,
    ) -> dict:
        """建解析任务。

        ``status`` 默认 ``parsing``、``stage`` 默认 ``queued``（DDL 默认值）。
        """
        if last_run_version < 1:
            raise ValidationError(
                message="last_run_version 必须 >= 1",
                reason=ReasonCode.VALIDATION_FAILED,
            )
        pid = _new_id("par")
        now = datetime.now(UTC)
        await session.execute(
            text(
                """
                INSERT INTO asset_parse_task (
                    tenant_id, workspace_id, parse_id, library_id,
                    asset_id, status, stage, progress, retry_count,
                    error_code, retryable, degrade, created_at, updated_at,
                    revision, workflow_run_id, last_run_version, index_status,
                    asset_version_id, business_node_id, points_reservation_id, points_reserved
                ) VALUES (
                    :t, :w, :pid, :lib,
                    :aid, 'parsing', 'queued', 0, 0,
                    NULL, 1, CAST('{}' AS JSON), :now, :now,
                    1, :wrid, :rv, 'pending',
                    :avid, :node, :prid, :pres
                )
                """
            ),
            {
                "t": tenant_id,
                "w": workspace_id,
                "pid": pid,
                "lib": library_id,
                "aid": asset_id,
                "now": to_db_naive(now),
                "wrid": workflow_run_id,
                "rv": last_run_version,
                "avid": asset_version_id,
                "node": business_node_id,
                "prid": points_reservation_id,
                "pres": points_reserved,
            },
        )
        return {"parse_id": pid, "status": "parsing", "stage": "queued"}

    async def get_by_run_id(
        self, session: AsyncSession, *, tenant_id: str, run_id: str
    ) -> dict | None:
        """按 ``workflow_run_id`` 取解析任务（run 派发 → 业务对象的一次解析）。

        ``AS-*`` 的入库接口在**同一事务**里建 run 与解析任务并写死
        ``workflow_run_id``（``asset_parse_task.workflow_run_id`` 是 NOT NULL），
        一个 run 只对应一个解析任务，所以这是确定解析而不是猜。

        只取派发需要的列；解析细节由 ``handle_parse`` 自己重读。
        """
        row = (
            await session.execute(
                text(
                    "SELECT parse_id, status, revision, points_reservation_id,"
                    " points_reserved FROM asset_parse_task"
                    " WHERE tenant_id = :t AND workflow_run_id = :rid LIMIT 1"
                ),
                {"t": tenant_id, "rid": run_id},
            )
        ).mappings().first()
        return dict(row) if row else None

    async def advance(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        parse_id: str,
        expected_revision: int,
        expected_run_version: int,
        stage: str | None = None,
        progress: int | None = None,
        status: str | None = None,
        index_status: str | None = None,
    ) -> None:
        """推进任务进度。

        ## 两个校验缺一不可

        1. ``revision`` CAS —— 防并发推进
        2. **``last_run_version``** —— 防**陈旧 worker** 回写

        第 2 点尤其重要：任务重试后，第 1 次运行的 worker 可能才回来。
        若不校验，旧结果会覆盖新结果。
        """
        if stage is not None and stage not in PARSE_STAGES:
            raise ValidationError(
                message=f"非法 stage {stage}；允许 {list(PARSE_STAGES)}",
                reason=ReasonCode.VALIDATION_FAILED,
            )
        if status is not None and status not in PARSE_STATUS:
            raise ValidationError(
                message=f"非法 status {status}",
                reason=ReasonCode.VALIDATION_FAILED,
            )
        if index_status is not None and index_status not in INDEX_STATUS:
            raise ValidationError(
                message=f"非法 index_status {index_status}",
                reason=ReasonCode.VALIDATION_FAILED,
            )
        if progress is not None and not (0 <= progress <= 100):
            raise ValidationError(
                message="progress 必须在 0-100",
                reason=ReasonCode.VALIDATION_FAILED,
            )

        sets = ["updated_at = :now", "revision = revision + 1"]
        params: dict[str, Any] = {
            "t": tenant_id,
            "pid": parse_id,
            "rev": expected_revision,
            "rv": expected_run_version,
        }
        if stage is not None:
            sets.append("stage = :stage")
            params["stage"] = stage
        if progress is not None:
            sets.append("progress = :progress")
            params["progress"] = progress
        if status is not None:
            sets.append("status = :status")
            params["status"] = status
        if index_status is not None:
            sets.append("index_status = :istatus")
            params["istatus"] = index_status
        params["now"] = to_db_naive(datetime.now(UTC))

        result = await session.execute(
            text(
                f"""
                UPDATE asset_parse_task
                   SET {", ".join(sets)}
                 WHERE tenant_id = :t AND parse_id = :pid
                   AND revision = :rev AND last_run_version = :rv
                """
            ),
            params,
        )
        if (result.rowcount or 0) != 1:
            raise ConflictError(
                message="任务已被修改或本次运行已过期（陈旧 worker 回写被拒）"
            )

    async def fail(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        parse_id: str,
        expected_revision: int,
        expected_run_version: int,
        error_code: str,
        retryable: bool,
        degrade: dict | None = None,
    ) -> None:
        """标记失败。``retryable`` 决定是否允许重试。"""
        now = datetime.now(UTC)
        result = await session.execute(
            text(
                """
                UPDATE asset_parse_task
                   SET status = 'failed', error_code = :ec, retryable = :rt,
                       degrade = CAST(:deg AS JSON),
                       updated_at = :now, revision = revision + 1
                 WHERE tenant_id = :t AND parse_id = :pid
                   AND revision = :rev AND last_run_version = :rv
                """
            ),
            {
                "t": tenant_id,
                "pid": parse_id,
                "rev": expected_revision,
                "rv": expected_run_version,
                "ec": error_code,
                "rt": 1 if retryable else 0,
                "deg": _j(degrade or {}),
                "now": to_db_naive(now),
            },
        )
        if (result.rowcount or 0) != 1:
            raise ConflictError(message="任务已被修改或本次运行已过期")

    async def bump_run_version(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        parse_id: str,
        expected_revision: int,
    ) -> int:
        """任务重试时递增 ``last_run_version``。

        **这是防陈旧写入的关键动作**：递增后，
        所有旧运行的回写都会因 ``last_run_version`` 不匹配被拒。
        """
        now = datetime.now(UTC)
        result = await session.execute(
            text(
                """
                UPDATE asset_parse_task
                   SET last_run_version = last_run_version + 1,
                       retry_count = retry_count + 1,
                       status = 'parsing', stage = 'queued', progress = 0,
                       error_code = NULL,
                       updated_at = :now, revision = revision + 1
                 WHERE tenant_id = :t AND parse_id = :pid AND revision = :rev
                   AND retryable = 1
                """
            ),
            {
                "t": tenant_id,
                "pid": parse_id,
                "rev": expected_revision,
                "now": to_db_naive(now),
            },
        )
        if (result.rowcount or 0) != 1:
            raise ConflictError(message="任务不可重试或已被修改")

        cur = (
            await session.execute(
                text(
                    "SELECT last_run_version FROM asset_parse_task "
                    "WHERE tenant_id = :t AND parse_id = :pid"
                ),
                {"t": tenant_id, "pid": parse_id},
            )
        ).scalar_one()
        return int(cur)

    async def save_degrade(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        parse_id: str,
        expected_revision: int,
        expected_run_version: int,
        degrade: dict,
    ) -> None:
        """只更新 ``degrade`` JSON（不推进 stage/status），CAS 同 revision + run_version。

        W3：记录/更新 BV 受理的外部任务证据（``brandvault_task_id`` /
        ``brandvault_asset_uid`` / ``brandvault_status``）——查单结果要能落下来，
        下次执行凭已知 ID 只查单不重新提交。
        """
        now = datetime.now(UTC)
        result = await session.execute(
            text(
                """
                UPDATE asset_parse_task
                   SET degrade = CAST(:deg AS JSON),
                       updated_at = :now, revision = revision + 1
                 WHERE tenant_id = :t AND parse_id = :pid
                   AND revision = :rev AND last_run_version = :rv
                """
            ),
            {
                "t": tenant_id,
                "pid": parse_id,
                "rev": expected_revision,
                "rv": expected_run_version,
                "deg": _j(degrade or {}),
                "now": to_db_naive(now),
            },
        )
        if (result.rowcount or 0) != 1:
            raise ConflictError(message="任务已被修改或本次运行已过期（陈旧 worker 回写被拒）")

    async def get(
        self, session: AsyncSession, *, tenant_id: str, parse_id: str
    ) -> dict | None:
        row = (
            await session.execute(
                text(
                    """
                    SELECT tenant_id, workspace_id, parse_id, library_id,
                           asset_id, status, stage, progress, retry_count,
                           error_code, retryable, degrade, created_at, updated_at,
                           revision, workflow_run_id, last_run_version, index_status,
                           asset_version_id, business_node_id
                      FROM asset_parse_task
                     WHERE tenant_id = :t AND parse_id = :pid
                     LIMIT 1
                    """
                ),
                {"t": tenant_id, "pid": parse_id},
            )
        ).mappings().first()
        if not row:
            return None
        d = dict(row)
        d["degrade"] = _json_out(d["degrade"])
        d["created_at"] = ensure_utc(d["created_at"])
        d["updated_at"] = ensure_utc(d["updated_at"])
        return d


class ChunkRepository:
    """分块。**点位只在索引版本内唯一**。"""

    async def bulk_create(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        workspace_id: str,
        library_id: str,
        business_node_id: str,
        index_version_id: str,
        embedding_model_version_id: str,
        source_type: str,
        chunks: list[dict],
        asset_uid: str | None = None,
        knowledge_id: str | None = None,
        asset_version_id: str | None = None,
        source_revision: int = 1,
        tokenizer_version: str | None = None,
    ) -> int:
        """批量建分块。返回条数。

        ``chunks`` 每项：``{"point_id", "text", "start_ts"?, "end_ts"?, "tags"?}``。

        **``point_id`` 在 ``(tenant, index_version_id)`` 内唯一**——
        同一索引版本内重复点位会撞唯一键，由 DDL 兜底。
        """
        if source_type not in CHUNK_SOURCE_TYPES:
            raise ValidationError(
                message=f"非法 source_type {source_type}",
                reason=ReasonCode.VALIDATION_FAILED,
            )
        if not chunks:
            return 0
        if source_revision < 1:
            raise ValidationError(
                message="source_revision 必须 >= 1",
                reason=ReasonCode.VALIDATION_FAILED,
            )

        now = datetime.now(UTC)
        inserted = 0
        for c in chunks:
            pid_pt = c.get("point_id")
            txt = c.get("text")
            if not pid_pt or txt is None:
                raise ValidationError(
                    message="每块必须含 point_id 与 text",
                    reason=ReasonCode.VALIDATION_FAILED,
                )
            cid = _new_id("chk")
            await session.execute(
                text(
                    """
                    INSERT INTO asset_chunk (
                        tenant_id, workspace_id, chunk_id, library_id,
                        source_type, asset_uid, knowledge_id, point_id,
                        start_ts, end_ts, text, tags,
                        created_at, updated_at, revision,
                        asset_version_id, source_revision, index_version_id,
                        embedding_model_version_id, tokenizer_version,
                        chunk_hash, business_node_id
                    ) VALUES (
                        :t, :w, :cid, :lib,
                        :stype, :auid, :kid, :pid,
                        :start, :end, :txt, CAST(:tags AS JSON),
                        :now, :now, 1,
                        :avid, :srev, :ivid,
                        :emvid, :tokv,
                        :chash, :node
                    )
                    """
                ),
                {
                    "t": tenant_id,
                    "w": workspace_id,
                    "cid": cid,
                    "lib": library_id,
                    "stype": source_type,
                    "auid": asset_uid,
                    "kid": knowledge_id,
                    "pid": pid_pt,
                    "start": c.get("start_ts"),
                    "end": c.get("end_ts"),
                    "txt": txt,
                    "tags": _j(c.get("tags") or []),
                    "now": to_db_naive(now),
                    "avid": asset_version_id,
                    "srev": source_revision,
                    "ivid": index_version_id,
                    "emvid": embedding_model_version_id,
                    "tokv": tokenizer_version,
                    "chash": chunk_fingerprint(txt, pid_pt),
                    "node": business_node_id,
                },
            )
            inserted += 1
        log.info(
            "分块已写入",
            extra=log_extra(event_name="asset.chunk.bulk_created"),
        )
        return inserted

    async def list_by_version(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        index_version_id: str,
        limit: int = 1000,
        asset_version_id: str | None = None,
        library_id: str | None = None,
        business_node_id: str | None = None,
        asset_id: str | None = None,
    ) -> list[dict]:
        """按索引版本取分块。

        **BUG-01**：共享索引里一个 ``index_version_id`` 下会有很多素材/版本的分块；
        以前只按 ``(tenant, index_version_id)`` 取，``AI-05`` 详情会串出别的素材
        或旧版本的正文。传 ``asset_version_id`` 时按版本精确过滤，不再越权返回。
        """
        sql = """
                    SELECT chunk_id, point_id, text, start_ts, end_ts, tags,
                           source_type, asset_version_id, source_revision,
                           embedding_model_version_id, tokenizer_version,
                           created_at
                      FROM asset_chunk
                     WHERE tenant_id = :t AND index_version_id = :ivid
        """
        params: dict[str, Any] = {"t": tenant_id, "ivid": index_version_id, "lim": limit}
        if not asset_version_id:
            return []
        sql += " AND asset_version_id = :avid AND source_type = 'asset'"
        params["avid"] = asset_version_id
        for column, value in (("library_id", library_id), ("business_node_id", business_node_id),
                              ("asset_uid", asset_id)):
            if value is not None:
                sql += f" AND {column} = :{column}"
                params[column] = value
        sql += " ORDER BY point_id LIMIT :lim"
        rows = (await session.execute(text(sql), params)).mappings().all()
        return [
            {
                **dict(r),
                "tags": _json_out(r["tags"]),
                "created_at": ensure_utc(r["created_at"]),
            }
            for r in rows
        ]

    async def verify_integrity(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        index_version_id: str,
    ) -> dict:
        """校验分块内容指纹是否与源一致（**检测索引陈旧**）。

        返回 ``{"total": n, "mismatched": [...], "ok": bool}``。
        """
        rows = (
            await session.execute(
                text(
                    """
                    SELECT point_id, text, chunk_hash
                      FROM asset_chunk
                     WHERE tenant_id = :t AND index_version_id = :ivid
                    """
                ),
                {"t": tenant_id, "ivid": index_version_id},
            )
        ).mappings().all()

        mismatched: list[str] = []
        for r in rows:
            expected = chunk_fingerprint(r["text"] or "", r["point_id"])
            if bytes(r["chunk_hash"]) != expected:
                mismatched.append(r["point_id"])

        return {
            "total": len(rows),
            "mismatched": mismatched,
            "ok": not mismatched,
        }


class IndexVersionRepository:
    """索引版本。**别名/物理集合分离**，支持蓝绿切换。"""

    async def create(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        workspace_id: str,
        library_id: str,
        business_node_id: str,
        scope_key: str,
        index_kind: str,
        collection_alias: str,
        physical_collection: str,
        embedding_model_version_id: str,
        dimensions: int,
        distance_metric: str = "cosine",
        tokenizer_version: str | None = None,
        index_config: dict | None = None,
        status: str = "building",
    ) -> dict:
        """建索引版本（默认 ``building``，不激活）。"""
        if status not in INDEX_VERSION_STATUS:
            raise ValidationError(
                message=f"非法状态 {status}",
                reason=ReasonCode.VALIDATION_FAILED,
            )
        if dimensions <= 0:
            raise ValidationError(
                message="dimensions 必须 > 0",
                reason=ReasonCode.VALIDATION_FAILED,
            )
        if distance_metric not in ("cosine", "dot", "euclid"):
            raise ValidationError(
                message="distance_metric 只支持 cosine/dot/euclid",
                reason=ReasonCode.VALIDATION_FAILED,
            )
        if not collection_alias or len(collection_alias) > 128:
            raise ValidationError(
                message="collection_alias 非法",
                reason=ReasonCode.VALIDATION_FAILED,
            )
        if not physical_collection or len(physical_collection) > 128:
            raise ValidationError(
                message="physical_collection 非法",
                reason=ReasonCode.VALIDATION_FAILED,
            )

        iv_id = _new_id("idx")
        now = datetime.now(UTC)
        await session.execute(
            text(
                """
                INSERT INTO asset_index_version (
                    index_version_id, tenant_id, workspace_id, library_id,
                    index_kind, collection_alias, physical_collection,
                    embedding_model_version_id, dimensions, distance_metric,
                    tokenizer_version, status, source_watermark, activated_at,
                    created_at, updated_at, revision,
                    scope_key, active_alias, index_config, business_node_id,
                    hierarchy_projection_revision
                ) VALUES (
                    :ivid, :t, :w, :lib,
                    :kind, :alias, :phys,
                    :emvid, :dim, :metric,
                    :tokv, :status, NULL, NULL,
                    :now, :now, 1,
                    :sk, NULL, CAST(:cfg AS JSON), :node,
                    0
                )
                """
            ),
            {
                "ivid": iv_id,
                "t": tenant_id,
                "w": workspace_id,
                "lib": library_id,
                "kind": index_kind,
                "alias": collection_alias,
                "phys": physical_collection,
                "emvid": embedding_model_version_id,
                "dim": dimensions,
                "metric": distance_metric,
                "tokv": tokenizer_version,
                "status": status,
                "now": to_db_naive(now),
                "sk": scope_key,
                "cfg": _j(index_config or {}),
                "node": business_node_id,
            },
        )
        return {"index_version_id": iv_id, "status": status}

    async def activate(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        index_version_id: str,
        expected_revision: int,
        active_alias: str | None = None,
    ) -> None:
        """激活版本（蓝绿切换）。

        ## 三步，顺序不能错

        1. **先把同作用域同类型的旧 active 置 ``retired``**
           —— 否则撞唯一键 ``(tenant, scope_key, index_kind, active_alias)``
        2. 把目标版本置 ``active`` 并设 ``active_alias``
        3. 设 ``activated_at``

        ``active_alias`` 默认用 ``collection_alias``——应用只认别名。
        """
        cur = (
            await session.execute(
                text(
                    """
                    SELECT index_version_id, scope_key, index_kind,
                           collection_alias, revision, status
                      FROM asset_index_version
                     WHERE tenant_id = :t AND index_version_id = :ivid
                     LIMIT 1
                    """
                ),
                {"t": tenant_id, "ivid": index_version_id},
            )
        ).mappings().first()
        if cur is None:
            raise NotFoundError(message="索引版本不存在")
        if cur["revision"] != expected_revision:
            raise ConflictError(message="索引版本已被修改，请刷新后重试")

        alias = active_alias or cur["collection_alias"]
        now = datetime.now(UTC)

        # 1. 先退役同作用域同类型的旧 active
        await session.execute(
            text(
                """
                UPDATE asset_index_version
                   SET status = 'retired', active_alias = NULL,
                       updated_at = :now, revision = revision + 1
                 WHERE tenant_id = :t AND scope_key = :sk AND index_kind = :kind
                   AND status = 'active' AND index_version_id <> :ivid
                """
            ),
            {
                "t": tenant_id,
                "sk": cur["scope_key"],
                "kind": cur["index_kind"],
                "ivid": index_version_id,
                "now": to_db_naive(now),
            },
        )

        # 2. 激活目标
        result = await session.execute(
            text(
                """
                UPDATE asset_index_version
                   SET status = 'active', active_alias = :alias,
                       activated_at = :now, updated_at = :now,
                       revision = revision + 1
                 WHERE tenant_id = :t AND index_version_id = :ivid
                   AND revision = :rev
                """
            ),
            {
                "t": tenant_id,
                "ivid": index_version_id,
                "alias": alias,
                "rev": expected_revision,
                "now": to_db_naive(now),
            },
        )
        if (result.rowcount or 0) != 1:
            raise ConflictError(message="索引版本已被修改")

        log.info(
            "索引版本已激活",
            extra=log_extra(event_name="asset.index_version.activated"),
        )

    async def get_active(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        scope_key: str,
        index_kind: str,
    ) -> dict | None:
        """取当前活跃版本（应用侧只认这个）。

        **一个作用域+类型只有一个 active**（由唯一键保证）。
        """
        row = (
            await session.execute(
                text(
                    """
                    SELECT index_version_id, index_kind, collection_alias,
                           physical_collection, active_alias,
                           embedding_model_version_id, dimensions,
                           distance_metric, tokenizer_version, status,
                           activated_at, revision
                      FROM asset_index_version
                     WHERE tenant_id = :t AND scope_key = :sk
                       AND index_kind = :kind AND status = 'active'
                     LIMIT 1
                    """
                ),
                {"t": tenant_id, "sk": scope_key, "kind": index_kind},
            )
        ).mappings().first()
        if not row:
            return None
        d = dict(row)
        d["activated_at"] = ensure_utc(d["activated_at"])
        return d

    async def retire(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        index_version_id: str,
        expected_revision: int,
    ) -> None:
        """退役版本（清理前调用）。"""
        now = datetime.now(UTC)
        result = await session.execute(
            text(
                """
                UPDATE asset_index_version
                   SET status = 'retired', active_alias = NULL,
                       updated_at = :now, revision = revision + 1
                 WHERE tenant_id = :t AND index_version_id = :ivid
                   AND revision = :rev AND status <> 'retired'
                """
            ),
            {
                "t": tenant_id,
                "ivid": index_version_id,
                "rev": expected_revision,
                "now": to_db_naive(now),
            },
        )
        if (result.rowcount or 0) != 1:
            raise ConflictError(message="索引版本已退役或已被修改")


class AuditRecordRepository:
    """领域审核记录（``asset_audit_record``）。

    合规结果（`31:537` SafetyReviewView）由 runner 写进 ``violations`` JSON
    列（版本化信封），AI-03 只按 ``result_ref`` 点查后投影，不做列举/聚合。
    ``decision_hash`` 保持 ``BINARY(32)`` 原样返回，由调用方转 hex——
    在仓储层提前转字符串会让「列 vs 视图」的一致性校验失去意义。
    """

    async def get(
        self, session: AsyncSession, *, tenant_id: str, audit_id: str
    ) -> dict | None:
        row = (
            await session.execute(
                text(
                    """
                    SELECT tenant_id, workspace_id, audit_id, library_id,
                           target_type, target_id, modality, result, violations,
                           compliance_score, workflow_run_ref, rule_version,
                           decision_hash, created_at, updated_at, revision,
                           target_revision, business_node_id
                      FROM asset_audit_record
                     WHERE tenant_id = :t AND audit_id = :aid
                     LIMIT 1
                    """
                ),
                {"t": tenant_id, "aid": audit_id},
            )
        ).mappings().first()
        if not row:
            return None
        d = dict(row)
        d["violations"] = _json_out(d["violations"])
        d["created_at"] = ensure_utc(d["created_at"])
        d["updated_at"] = ensure_utc(d["updated_at"])
        return d
