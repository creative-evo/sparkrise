"""asset 知识库 / 阶段缓存 / 迁移记录。

依据（真实 DDL 反查，2026-12-11）：

| 表 | 唯一键 | 语义 |
| --- | --- | --- |
| ``asset_knowledge`` | ``(tenant, library_id, knowledge_id)`` | 知识条目（有软删） |
| ``asset_stage_cache`` | ``(tenant, asset_version_id, stage, stage_version, input_hash)`` | **计算缓存 5 元键** |
| ``asset_migration_record`` | ``(tenant, command_id)`` | **迁移命令幂等** |

## 三个核心设计

### 1. ``stage_cache`` 的 5 元键 = 幂等计算

```
(asset_version_id, stage, stage_version, input_hash)
```

- ``asset_version_id`` —— 算的是哪个版本
- ``stage`` —— 哪个处理阶段
- ``stage_version`` —— 阶段实现的版本（算法变了要重算）
- ``input_hash`` —— 输入参数的指纹

**含义**：这四个都相同 → 结果必然相同 → 直接用缓存。

**为什么不只用 input_hash**：
同一输入在不同**阶段版本**下结果可能不同（算法升级）。
只按 input_hash 缓存会导致升级算法后仍返回旧结果——这是最隐蔽的缓存 bug。

### 2. ``knowledge`` 的双状态

| 字段 | 含义 |
| --- | --- |
| ``parse_status`` | 解析状态（parsing/ready/failed） |
| ``index_status`` | 索引状态（pending/indexing/ready/stale） |

**为什么分开**：知识条目可以先解析完、等待索引；也可以索引陈旧了要重建。
两个状态独立演进。

### 3. ``migration_record`` 的 ``result_mapping``

迁移是「从 A 库到 B 库」的对象搬移。``result_mapping`` 存
「旧 id → 新 id」的映射。

**为什么必须存**：迁移后所有引用旧 id 的地方都要改。
没有映射表就无法批量重写引用，也无法回答「这个旧对象去哪了」。
"""

from __future__ import annotations

import hashlib
import json
import secrets
from datetime import UTC, datetime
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
from sparkrise.modules.asset.infrastructure.persistence.pagination import (
    clamp_limit,
    cursor_where,
    decode_cursor,
    split_page,
)

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

log = get_logger("asset.knowledge")

#: 知识来源类型（DDL 默认 other）
KNOWLEDGE_SOURCE_TYPES: frozenset[str] = frozenset(
    {"file", "url", "text", "qa", "sop", "other"}
)

#: 解析状态
KNOWLEDGE_PARSE_STATUS: frozenset[str] = frozenset(
    {"parsing", "ready", "failed"}
)

#: 索引状态（与 parse_task 共用语义）
KNOWLEDGE_INDEX_STATUS: frozenset[str] = frozenset(
    {"pending", "indexing", "ready", "failed", "stale"}
)

#: 阶段缓存状态
STAGE_CACHE_STATUS: frozenset[str] = frozenset(
    {"pending", "ready", "failed", "invalidated"}
)

#: 迁移动作
MIGRATION_ACTIONS: frozenset[str] = frozenset(
    {"copy", "move", "merge", "split"}
)

#: 迁移状态
MIGRATION_STATUS: frozenset[str] = frozenset(
    {"pending", "running", "completed", "failed", "rolled_back"}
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


def content_fingerprint(content: str) -> bytes:
    """知识内容指纹（``BINARY(32)``）。"""
    return hashlib.sha256(content.encode("utf-8")).digest()


def input_fingerprint(payload: dict) -> bytes:
    """阶段输入指纹（``BINARY(32)``）。

    **``sort_keys=True`` 必须**：字典序不稳定会让同输入算出不同 hash，
    缓存永久 miss（比缓存错误更难发现——只是变慢，不报错）。
    """
    return hashlib.sha256(_j(payload).encode("utf-8")).digest()


class KnowledgeRepository:
    """知识库条目。"""

    async def create(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        workspace_id: str,
        library_id: str,
        business_node_id: str,
        title: str,
        content: str,
        source_type: str = "other",
        content_key: str | None = None,
        tags: list[str] | None = None,
        object_id: str | None = None,
        license_evidence_object_id: str | None = None,
        license_snapshot: dict | None = None,
        rights_status: str = "unknown",
        workflow_run_id: str | None = None,
        source_revision: int = 1,
    ) -> dict:
        """建知识条目。

        ``source_hash`` 自动由 ``content`` 计算——用于判断「内容是否变过」。
        """
        if not title.strip() or len(title) > 255:
            raise ValidationError(
                message="title 非法（1-255 字符）", reason=ReasonCode.VALIDATION_FAILED
            )
        if not content:
            raise ValidationError(
                message="content 不能为空", reason=ReasonCode.VALIDATION_FAILED
            )
        if source_type not in KNOWLEDGE_SOURCE_TYPES:
            raise ValidationError(
                message=f"非法 source_type {source_type}；允许 {sorted(KNOWLEDGE_SOURCE_TYPES)}",
                reason=ReasonCode.VALIDATION_FAILED,
            )
        if source_revision < 1:
            raise ValidationError(
                message="source_revision 必须 >= 1",
                reason=ReasonCode.VALIDATION_FAILED,
            )

        kid = _new_id("kno")
        now = datetime.now(UTC)
        await session.execute(
            text(
                """
                INSERT INTO asset_knowledge (
                    tenant_id, workspace_id, knowledge_id, library_id,
                    title, source_type, content, content_key, parse_status,
                    tags, error_code, created_at, updated_at, revision,
                    source_revision, source_hash, object_id,
                    license_evidence_object_id, license_snapshot, rights_status,
                    deleted_at, workflow_run_id, index_status, business_node_id
                ) VALUES (
                    :t, :w, :kid, :lib,
                    :title, :stype, :content, :ckey, 'parsing',
                    CAST(:tags AS JSON), NULL, :now, :now, 1,
                    :srev, :shash, :oid,
                    :leoid, CAST(:lic AS JSON), :rights,
                    NULL, :wrid, 'pending', :node
                )
                """
            ),
            {
                "t": tenant_id,
                "w": workspace_id,
                "kid": kid,
                "lib": library_id,
                "title": title,
                "stype": source_type,
                "content": content,
                "ckey": content_key,
                "tags": _j(tags or []),
                "now": to_db_naive(now),
                "srev": source_revision,
                "shash": content_fingerprint(content),
                "oid": object_id,
                "leoid": license_evidence_object_id,
                "lic": _j(license_snapshot or {}),
                "rights": rights_status,
                "wrid": workflow_run_id,
                "node": business_node_id,
            },
        )
        return {"knowledge_id": kid, "source_hash": content_fingerprint(content).hex()}

    async def get(
        self, session: AsyncSession, *, tenant_id: str, knowledge_id: str
    ) -> dict | None:
        row = (
            await session.execute(
                text(
                    """
                    SELECT tenant_id, workspace_id, knowledge_id, library_id,
                           title, source_type, content, content_key, parse_status,
                           tags, error_code, created_at, updated_at, revision,
                           source_revision, source_hash, object_id,
                           license_evidence_object_id, license_snapshot, rights_status,
                           deleted_at, workflow_run_id, index_status, business_node_id
                      FROM asset_knowledge
                     WHERE tenant_id = :t AND knowledge_id = :kid
                     LIMIT 1
                    """
                ),
                {"t": tenant_id, "kid": knowledge_id},
            )
        ).mappings().first()
        if not row:
            return None
        d = dict(row)
        d["tags"] = _json_out(d["tags"])
        d["license_snapshot"] = _json_out(d["license_snapshot"])
        d["source_hash"] = bytes(d["source_hash"]).hex() if d["source_hash"] else None
        for k in ("created_at", "updated_at", "deleted_at"):
            d[k] = ensure_utc(d[k])
        return d

    async def update_parse_status(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        knowledge_id: str,
        expected_revision: int,
        parse_status: str,
        error_code: str | None = None,
    ) -> None:
        """更新解析状态（CAS）。"""
        if parse_status not in KNOWLEDGE_PARSE_STATUS:
            raise ValidationError(
                message=f"非法 parse_status {parse_status}",
                reason=ReasonCode.VALIDATION_FAILED,
            )
        now = datetime.now(UTC)
        result = await session.execute(
            text(
                """
                UPDATE asset_knowledge
                   SET parse_status = :ps, error_code = :ec,
                       updated_at = :now, revision = revision + 1
                 WHERE tenant_id = :t AND knowledge_id = :kid AND revision = :rev
                """
            ),
            {
                "t": tenant_id,
                "kid": knowledge_id,
                "rev": expected_revision,
                "ps": parse_status,
                "ec": error_code,
                "now": to_db_naive(now),
            },
        )
        if (result.rowcount or 0) != 1:
            raise ConflictError(message="知识条目已被修改")

    async def update_index_status(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        knowledge_id: str,
        expected_revision: int,
        index_status: str,
    ) -> None:
        if index_status not in KNOWLEDGE_INDEX_STATUS:
            raise ValidationError(
                message=f"非法 index_status {index_status}",
                reason=ReasonCode.VALIDATION_FAILED,
            )
        now = datetime.now(UTC)
        result = await session.execute(
            text(
                """
                UPDATE asset_knowledge
                   SET index_status = :is_, updated_at = :now,
                       revision = revision + 1
                 WHERE tenant_id = :t AND knowledge_id = :kid AND revision = :rev
                """
            ),
            {
                "t": tenant_id,
                "kid": knowledge_id,
                "rev": expected_revision,
                "is_": index_status,
                "now": to_db_naive(now),
            },
        )
        if (result.rowcount or 0) != 1:
            raise ConflictError(message="知识条目已被修改")

    async def update_content(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        knowledge_id: str,
        expected_revision: int,
        content: str,
    ) -> dict:
        """更新内容。

        **会重置 ``index_status=pending``**——内容变了索引必然陈旧。
        同时 ``source_revision + 1``、``parse_status=parsing``。
        """
        if not content:
            raise ValidationError(
                message="content 不能为空", reason=ReasonCode.VALIDATION_FAILED
            )
        now = datetime.now(UTC)
        result = await session.execute(
            text(
                """
                UPDATE asset_knowledge
                   SET content = :content, source_hash = :shash,
                       source_revision = source_revision + 1,
                       parse_status = 'parsing', index_status = 'pending',
                       error_code = NULL,
                       updated_at = :now, revision = revision + 1
                 WHERE tenant_id = :t AND knowledge_id = :kid AND revision = :rev
                """
            ),
            {
                "t": tenant_id,
                "kid": knowledge_id,
                "rev": expected_revision,
                "content": content,
                "shash": content_fingerprint(content),
                "now": to_db_naive(now),
            },
        )
        if (result.rowcount or 0) != 1:
            raise ConflictError(message="知识条目已被修改")
        return {"source_hash": content_fingerprint(content).hex()}

    async def soft_delete(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        knowledge_id: str,
        expected_revision: int,
    ) -> None:
        now = datetime.now(UTC)
        result = await session.execute(
            text(
                """
                UPDATE asset_knowledge
                   SET deleted_at = :now, updated_at = :now, revision = revision + 1
                 WHERE tenant_id = :t AND knowledge_id = :kid
                   AND revision = :rev AND deleted_at IS NULL
                """
            ),
            {
                "t": tenant_id,
                "kid": knowledge_id,
                "rev": expected_revision,
                "now": to_db_naive(now),
            },
        )
        if (result.rowcount or 0) != 1:
            raise ConflictError(message="知识条目已被修改或不存在")

    async def list_by_library(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        library_id: str,
        cursor: str | None = None,
        limit: int = 50,
    ) -> tuple[list[dict], str | None]:
        """列本库知识条目（`AS-17` GET）。

        ## 列表不带 ``content``

        ``asset_knowledge.content`` 是 ``LONGTEXT``：一页 50 条整篇正文可能
        几十 MB，而列表页只显示标题/状态/标签。正文由 ``get`` 单条取。

        因此返回的行里 ``content`` 为空串——**不是正文丢了**，
        是这一页没查它；``KnowledgeView.content`` 在列表路径下就是这个语义。

        ## 游标

        ``"<created_at ISO>|<knowledge_id>"`` 是**不透明游标，前端不得解析或构造，
        只能原样回传**。退役（软删）的条目不再出现在列表里：
        `AS-18` 明确「阻断新检索/引用」。
        """
        limit = clamp_limit(limit)
        where, params = cursor_where("knowledge_id", decode_cursor(cursor))
        rows = (
            await session.execute(
                text(
                    f"""
                    SELECT tenant_id, workspace_id, knowledge_id, library_id,
                           title, source_type, '' AS content, content_key,
                           parse_status, tags, error_code, created_at, updated_at,
                           revision, source_revision, source_hash, object_id,
                           license_evidence_object_id, license_snapshot,
                           rights_status, deleted_at, workflow_run_id,
                           index_status, business_node_id
                      FROM asset_knowledge
                     WHERE tenant_id = :t AND library_id = :lib
                       AND deleted_at IS NULL
                       {where}
                     ORDER BY created_at DESC, knowledge_id DESC
                     LIMIT :lim
                    """
                ),
                {"t": tenant_id, "lib": library_id, "lim": limit + 1, **params},
            )
        ).mappings().all()
        return split_page(
            [_knowledge_row(r) for r in rows],
            limit,
            id_of=lambda d: str(d["knowledge_id"]),
            created_of=lambda d: d["created_at"],
        )


class StageCacheRepository:
    """阶段计算缓存。**5 元键**决定命中。"""

    async def get_or_compute(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        workspace_id: str,
        library_id: str,
        business_node_id: str,
        asset_uid: str,
        asset_version_id: str,
        stage: str,
        stage_version: str,
        input_payload: dict,
        model_version_id: str | None = None,
        prompt_version_id: str | None = None,
    ) -> dict | None:
        """查缓存。

        命中条件（**4 个维度全匹配**）：

        1. ``asset_version_id`` —— 同一版本
        2. ``stage`` —— 同一阶段
        3. ``stage_version`` —— **同一实现版本**（算法变了不能复用）
        4. ``input_hash`` —— 同一输入

        只命中 ``status='ready'`` 的记录。
        """
        ihash = input_fingerprint(input_payload)
        row = (
            await session.execute(
                text(
                    """
                    SELECT cache_id, output_json, output_ref, status, revision,
                           model_version_id, prompt_version_id, created_at
                      FROM asset_stage_cache
                     WHERE tenant_id = :t AND asset_version_id = :avid
                       AND stage = :stage AND stage_version = :sver
                       AND input_hash = :ihash
                       AND status = 'ready'
                     LIMIT 1
                    """
                ),
                {
                    "t": tenant_id,
                    "avid": asset_version_id,
                    "stage": stage,
                    "sver": stage_version,
                    "ihash": ihash,
                },
            )
        ).mappings().first()
        if not row:
            return None
        d = dict(row)
        d["output_json"] = _json_out(d["output_json"])
        d["created_at"] = ensure_utc(d["created_at"])
        return d

    async def store(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        workspace_id: str,
        library_id: str,
        business_node_id: str,
        asset_uid: str,
        asset_version_id: str,
        stage: str,
        stage_version: str,
        input_payload: dict,
        output_json: dict,
        output_ref: str | None = None,
        model_version_id: str | None = None,
        prompt_version_id: str | None = None,
        status: str = "ready",
    ) -> str:
        """写缓存。若同键已存在则更新（``revision + 1``）。"""
        if status not in STAGE_CACHE_STATUS:
            raise ValidationError(
                message=f"非法状态 {status}", reason=ReasonCode.VALIDATION_FAILED
            )
        ihash = input_fingerprint(input_payload)
        now = datetime.now(UTC)

        existing = (
            await session.execute(
                text(
                    """
                    SELECT cache_id, revision FROM asset_stage_cache
                     WHERE tenant_id = :t AND asset_version_id = :avid
                       AND stage = :stage AND stage_version = :sver
                       AND input_hash = :ihash
                     LIMIT 1
                    """
                ),
                {
                    "t": tenant_id,
                    "avid": asset_version_id,
                    "stage": stage,
                    "sver": stage_version,
                    "ihash": ihash,
                },
            )
        ).mappings().first()

        if existing:
            await session.execute(
                text(
                    """
                    UPDATE asset_stage_cache
                       SET output_json = CAST(:out AS JSON), output_ref = :oref,
                           model_version_id = :mvid, prompt_version_id = :pvid,
                           status = :status,
                           updated_at = :now, revision = revision + 1
                     WHERE tenant_id = :t AND cache_id = :cid
                    """
                ),
                {
                    "t": tenant_id,
                    "cid": existing["cache_id"],
                    "out": _j(output_json),
                    "oref": output_ref,
                    "mvid": model_version_id,
                    "pvid": prompt_version_id,
                    "status": status,
                    "now": to_db_naive(now),
                },
            )
            return str(existing["cache_id"])

        cid = _new_id("cac")
        await session.execute(
            text(
                """
                INSERT INTO asset_stage_cache (
                    tenant_id, workspace_id, library_id, asset_uid,
                    stage, stage_version, output_json, updated_at, created_at,
                    revision, cache_id, asset_version_id, input_hash,
                    output_ref, model_version_id, prompt_version_id, status,
                    business_node_id
                ) VALUES (
                    :t, :w, :lib, :auid,
                    :stage, :sver, CAST(:out AS JSON), :now, :now,
                    1, :cid, :avid, :ihash,
                    :oref, :mvid, :pvid, :status,
                    :node
                )
                """
            ),
            {
                "t": tenant_id,
                "w": workspace_id,
                "lib": library_id,
                "auid": asset_uid,
                "stage": stage,
                "sver": stage_version,
                "out": _j(output_json),
                "now": to_db_naive(now),
                "cid": cid,
                "avid": asset_version_id,
                "ihash": ihash,
                "oref": output_ref,
                "mvid": model_version_id,
                "pvid": prompt_version_id,
                "status": status,
                "node": business_node_id,
            },
        )
        return cid

    async def invalidate(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        asset_version_id: str,
        stage: str | None = None,
    ) -> int:
        """失效缓存（算法升级 / 人工清理）。

        ``stage=None`` 时失效该版本全部阶段。
        返回受影响条数。
        """
        now = datetime.now(UTC)
        if stage is not None:
            result = await session.execute(
                text(
                    """
                    UPDATE asset_stage_cache
                       SET status = 'invalidated', updated_at = :now,
                           revision = revision + 1
                     WHERE tenant_id = :t AND asset_version_id = :avid
                       AND stage = :stage AND status <> 'invalidated'
                    """
                ),
                {
                    "t": tenant_id,
                    "avid": asset_version_id,
                    "stage": stage,
                    "now": to_db_naive(now),
                },
            )
        else:
            result = await session.execute(
                text(
                    """
                    UPDATE asset_stage_cache
                       SET status = 'invalidated', updated_at = :now,
                           revision = revision + 1
                     WHERE tenant_id = :t AND asset_version_id = :avid
                       AND status <> 'invalidated'
                    """
                ),
                {"t": tenant_id, "avid": asset_version_id, "now": to_db_naive(now)},
            )
        return int(result.rowcount or 0)


class MigrationRecordRepository:
    """库迁移记录。**按 command_id 幂等**。"""

    async def create(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        workspace_id: str,
        library_id: str,
        business_node_id: str,
        command_id: str,
        object_type: str,
        object_id: str,
        from_library: str,
        to_library: str,
        action: str,
        source_revision: int = 1,
    ) -> dict:
        """发起迁移记录。

        **``command_id`` 唯一**：同一迁移命令重复提交只生效一次。

        ``from_library`` 必须与 ``to_library`` 不同——
        同库迁移是无意义操作，应拒绝（防止误操作写入脏数据）。
        """
        if action not in MIGRATION_ACTIONS:
            raise ValidationError(
                message=f"非法 action {action}；允许 {sorted(MIGRATION_ACTIONS)}",
                reason=ReasonCode.VALIDATION_FAILED,
            )
        if from_library == to_library:
            raise ValidationError(
                message="from_library 与 to_library 不能相同",
                reason=ReasonCode.VALIDATION_FAILED,
            )
        if source_revision < 1:
            raise ValidationError(
                message="source_revision 必须 >= 1",
                reason=ReasonCode.VALIDATION_FAILED,
            )

        existing = (
            await session.execute(
                text(
                    """
                    SELECT migration_id, revision FROM asset_migration_record
                     WHERE tenant_id = :t AND command_id = :cmd
                     LIMIT 1
                    """
                ),
                {"t": tenant_id, "cmd": command_id},
            )
        ).mappings().first()
        if existing:
            log.info(
                "迁移命令重复，返回已有记录",
                extra=log_extra(event_name="asset.migration.idempotent"),
            )
            return {
                "migration_id": existing["migration_id"],
                "idempotent": True,
                "revision": int(existing["revision"]),
            }

        mid = _new_id("mig")
        now = datetime.now(UTC)
        await session.execute(
            text(
                """
                INSERT INTO asset_migration_record (
                    tenant_id, workspace_id, migration_id, library_id,
                    object_type, object_id, from_library, to_library,
                    action, new_object_id, created_at, updated_at, revision,
                    command_id, status, source_revision, result_mapping,
                    approved_by, business_node_id
                ) VALUES (
                    :t, :w, :mid, :lib,
                    :otype, :oid, :fromlib, :tolib,
                    :action, NULL, :now, :now, 1,
                    :cmd, 'pending', :srev, CAST('{}' AS JSON),
                    NULL, :node
                )
                """
            ),
            {
                "t": tenant_id,
                "w": workspace_id,
                "mid": mid,
                "lib": library_id,
                "otype": object_type,
                "oid": object_id,
                "fromlib": from_library,
                "tolib": to_library,
                "action": action,
                "now": to_db_naive(now),
                "cmd": command_id,
                "srev": source_revision,
                "node": business_node_id,
            },
        )
        return {"migration_id": mid, "idempotent": False, "revision": 1}

    async def complete(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        migration_id: str,
        expected_revision: int,
        new_object_id: str,
        result_mapping: dict,
        approved_by: str | None = None,
    ) -> None:
        """标记迁移完成，记录新旧 id 映射。

        ``result_mapping`` 至少含 ``{object_id: new_object_id}``——
        后续批量重写引用时靠它。
        """
        now = datetime.now(UTC)
        result = await session.execute(
            text(
                """
                UPDATE asset_migration_record
                   SET status = 'completed', new_object_id = :nid,
                       result_mapping = CAST(:rm AS JSON),
                       approved_by = :appr,
                       updated_at = :now, revision = revision + 1
                 WHERE tenant_id = :t AND migration_id = :mid
                   AND revision = :rev AND status IN ('pending', 'running')
                """
            ),
            {
                "t": tenant_id,
                "mid": migration_id,
                "rev": expected_revision,
                "nid": new_object_id,
                "rm": _j(result_mapping),
                "appr": approved_by,
                "now": to_db_naive(now),
            },
        )
        if (result.rowcount or 0) != 1:
            raise ConflictError(message="迁移记录状态不允许完成")

    async def fail(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        migration_id: str,
        expected_revision: int,
    ) -> None:
        now = datetime.now(UTC)
        result = await session.execute(
            text(
                """
                UPDATE asset_migration_record
                   SET status = 'failed', updated_at = :now, revision = revision + 1
                 WHERE tenant_id = :t AND migration_id = :mid
                   AND revision = :rev AND status IN ('pending', 'running')
                """
            ),
            {
                "t": tenant_id,
                "mid": migration_id,
                "rev": expected_revision,
                "now": to_db_naive(now),
            },
        )
        if (result.rowcount or 0) != 1:
            raise ConflictError(message="迁移记录状态不允许失败")

    async def list_by_object(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        object_id: str,
        limit: int = 50,
    ) -> list[dict]:
        """查某对象的迁移历史（**追溯"这个对象搬过几次"**）。"""
        rows = (
            await session.execute(
                text(
                    """
                    SELECT migration_id, object_type, object_id,
                           from_library, to_library, action, new_object_id,
                           status, source_revision, result_mapping,
                           approved_by, created_at
                      FROM asset_migration_record
                     WHERE tenant_id = :t AND object_id = :oid
                     ORDER BY created_at DESC
                     LIMIT :lim
                    """
                ),
                {"t": tenant_id, "oid": object_id, "lim": limit},
            )
        ).mappings().all()
        return [
            {
                **dict(r),
                "result_mapping": _json_out(r["result_mapping"]),
                "created_at": ensure_utc(r["created_at"]),
            }
            for r in rows
        ]


def _knowledge_row(row) -> dict:  # type: ignore[no-untyped-def]
    """知识条目行 → 字典。``source_hash`` 是 ``BINARY(32)``，出参统一 hex。"""
    d = dict(row)
    d["tags"] = _json_out(d["tags"])
    d["license_snapshot"] = _json_out(d["license_snapshot"])
    d["source_hash"] = bytes(d["source_hash"]).hex() if d["source_hash"] else None
    d["content"] = d.get("content") or ""
    for key in ("created_at", "updated_at", "deleted_at"):
        d[key] = ensure_utc(d[key])
    return d
