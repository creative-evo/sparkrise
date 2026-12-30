"""asset 产物仓储（artifact / 导出 / 引用 / 许可 / 模型准入）。

依据（真实 DDL 反查，2026-12-11）：

| 表 | 唯一键 | 语义 |
| --- | --- | --- |
| ``asset_artifact`` | ``(tenant, producer_service, registration_command_id)`` | **生产者注册幂等** |
| ``asset_export_record`` | ``(tenant, command_id)`` | **导出命令幂等** |
| ``asset_asset_reference`` | 8 列联合 | **引用快照去重** |
| ``asset_asset_license`` | ``(tenant, asset_version_id, license_version)`` | **许可版本化** |
| ``asset_model_access_policy`` | ``(tenant, scope_key, model_version_id, stage)`` | **按作用域配置** |

## 三个核心设计意图

### 1. ``artifact`` 的 producer 溯源

字段组合 ``(producer_service, producer_run_id, producer_attempt_id,
producer_lease_epoch, registration_command_id)`` 构成**完整的生产溯源**：

- 哪个服务产出的
- 哪次运行（run）
- 第几次尝试（attempt）
- 租约代数（防止僵尸 worker 写入）
- 注册命令（幂等）

**含义**：任何产物都能追溯到"哪个 worker 的哪次尝试在什么租约下产生"。
这在排查"内容不对"类问题时至关重要。

### 2. ``artifact`` 的双快照

| 字段 | 内容 |
| --- | --- |
| ``source_snapshot`` | 输入是什么（素材/参数的快照） |
| ``scope_snapshot`` | 作用域是什么（租户/库/节点的快照） |

**含义**：产物生成后，即使源素材被改/删、节点被移动，
仍能知道"当时用的是什么输入、在什么范围下"。

### 3. ``asset_reference`` 的双向修订

唯一键含 **resource 侧**（`resource_id, resource_revision`）与
**consumer 侧**（`consumer_id, consumer_revision`）两个修订号。

**含义**：引用关系绑定"哪个版本的资源被哪个版本的消费者用了"。
任一侧修订都会产生新引用记录，而不是原地更新。
这样才能回答"第 3 版素材被哪些产物引用过"。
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
from sparkrise.common.db_cas import lock_row
from sparkrise.common.observability.logging import get_logger, log_extra
from sparkrise.modules.asset.infrastructure.persistence.pagination import (
    clamp_limit,
    cursor_where,
    decode_cursor,
    split_page,
)

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

log = get_logger("asset.artifact")

#: 产物状态（`26` DBT-015 未列举，按语义取）
ARTIFACT_STATUS: frozenset[str] = frozenset(
    {"pending", "ready", "failed", "archived"}
)

#: 引用状态
REFERENCE_STATUS: frozenset[str] = frozenset({"active", "released", "orphaned"})

#: 许可状态
LICENSE_STATUS: frozenset[str] = frozenset({"pending", "valid", "expired", "revoked"})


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


class ArtifactRepository:
    """产物注册。**按 producer 命令幂等**。"""

    async def register(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        workspace_id: str,
        library_id: str,
        business_node_id: str,
        object_id: str,
        file_key: str,
        producer_service: str,
        producer_run_id: str,
        producer_attempt_id: str,
        producer_lease_epoch: int,
        registration_command_id: str,
        content_id: str | None = None,
        task_id: str | None = None,
        version_no: int = 1,
        cover_object_id: str | None = None,
        cover_key: str | None = None,
        ai_label: bool = False,
        asset_refs: list | None = None,
        model_version_id: str | None = None,
        source_snapshot: dict | None = None,
        scope_snapshot: dict | None = None,
        edit_version_ref: str | None = None,
        status: str = "ready",
    ) -> dict:
        """注册产物。

        **幂等键是 ``(producer_service, registration_command_id)``**：
        同一服务用同一命令重复注册 → 返回已有 artifact，不新建。

        这不是「去重优化」，而是**正确性要求**：worker 重试时不能产生
        两份产物，否则下游会双计费、双导出。
        """
        if status not in ARTIFACT_STATUS:
            raise ValidationError(
                message=f"非法产物状态 {status}",
                reason=ReasonCode.VALIDATION_FAILED,
            )
        if producer_lease_epoch < 0:
            raise ValidationError(
                message="producer_lease_epoch 不能为负",
                reason=ReasonCode.VALIDATION_FAILED,
            )

        existing = (
            await session.execute(
                text(
                    """
                    SELECT artifact_id, revision FROM asset_artifact
                     WHERE tenant_id = :t AND producer_service = :svc
                       AND registration_command_id = :cmd
                     LIMIT 1
                    """
                ),
                {
                    "t": tenant_id,
                    "svc": producer_service,
                    "cmd": registration_command_id,
                },
            )
        ).mappings().first()
        if existing:
            log.info(
                "产物注册命令重复，返回已有记录",
                extra=log_extra(event_name="asset.artifact.idempotent"),
            )
            return {
                "artifact_id": existing["artifact_id"],
                "idempotent": True,
                "revision": int(existing["revision"]),
            }

        aid = _new_id("art")
        now = datetime.now(UTC)
        await session.execute(
            text(
                """
                INSERT INTO asset_artifact (
                    tenant_id, workspace_id, artifact_id, library_id,
                    content_id, task_id, version_no, status, archived,
                    file_key, cover_key, ai_label, asset_refs,
                    created_at, updated_at, revision,
                    producer_service, producer_run_id, producer_attempt_id,
                    producer_lease_epoch, registration_command_id,
                    object_id, cover_object_id, model_version_id,
                    source_snapshot, edit_version_ref, deleted_at,
                    business_node_id, scope_snapshot
                ) VALUES (
                    :t, :w, :aid, :lib,
                    :cid, :taskid, :vno, :status, 0,
                    :fkey, :ckey, :ai, CAST(:refs AS JSON),
                    :now, :now, 1,
                    :svc, :run, :att,
                    :epoch, :cmd,
                    :oid, :coid, :mvid,
                    CAST(:src AS JSON), :editref, NULL,
                    :node, CAST(:scope AS JSON)
                )
                """
            ),
            {
                "t": tenant_id,
                "w": workspace_id,
                "aid": aid,
                "lib": library_id,
                "cid": content_id,
                "taskid": task_id,
                "vno": version_no,
                "status": status,
                "fkey": file_key,
                "ckey": cover_key,
                "ai": 1 if ai_label else 0,
                "refs": _j(asset_refs or []),
                "now": to_db_naive(now),
                "svc": producer_service,
                "run": producer_run_id,
                "att": producer_attempt_id,
                "epoch": producer_lease_epoch,
                "cmd": registration_command_id,
                "oid": object_id,
                "coid": cover_object_id,
                "mvid": model_version_id,
                "src": _j(source_snapshot or {}),
                "editref": edit_version_ref,
                "node": business_node_id,
                "scope": _j(scope_snapshot or {}),
            },
        )
        log.info("产物已注册", extra=log_extra(event_name="asset.artifact.registered"))
        return {"artifact_id": aid, "idempotent": False, "revision": 1}

    async def get(
        self, session: AsyncSession, *, tenant_id: str, artifact_id: str
    ) -> dict | None:
        row = (
            await session.execute(
                text(
                    """
                    SELECT tenant_id, workspace_id, artifact_id, library_id,
                           content_id, task_id, version_no, status, archived,
                           file_key, cover_key, ai_label, asset_refs,
                           created_at, updated_at, revision,
                           producer_service, producer_run_id, producer_attempt_id,
                           producer_lease_epoch, registration_command_id,
                           object_id, cover_object_id, model_version_id,
                           source_snapshot, edit_version_ref, deleted_at,
                           business_node_id, scope_snapshot
                      FROM asset_artifact
                     WHERE tenant_id = :t AND artifact_id = :aid
                     LIMIT 1
                    """
                ),
                {"t": tenant_id, "aid": artifact_id},
            )
        ).mappings().first()
        if not row:
            return None
        d = dict(row)
        for k in ("asset_refs", "source_snapshot", "scope_snapshot"):
            d[k] = _json_out(d[k])
        for k in ("created_at", "updated_at", "deleted_at"):
            d[k] = ensure_utc(d[k])
        return d

    async def list_by_node(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        business_node_id: str,
        archived: bool | None = None,
        cursor: str | None = None,
        filters: str | None = None,
        limit: int = 50,
    ) -> tuple[list[dict], str | None]:
        """`AS-25` GET：按业务节点列产物，**游标分页**（`31:109` ``Page``）。

        ## 归档过滤为什么必须下推到 SQL

        原实现在拿到一页之后在内存里过滤：``limit`` 数的是**过滤前**的行，
        过滤掉几行后本页会变短，而 ``next_cursor`` 仍非空——前端会看到
        「空的一页但还有下一页」，甚至无限翻页。过滤条件进 ``WHERE`` 之后，
        ``limit + 1`` 判有无下一页才是准的。

        ## 排序 ``created_at DESC, artifact_id DESC``

        产物常由同一次生成任务批量写入，``created_at`` 极易撞车；只按时间
        分页会把同一时间戳的行切在页边界上，翻页重复或漏行。主键消歧后
        是全序（`31` §1 的默认排序）。

        游标带租户 + 节点 + 归档过滤的指纹：换节点却复用旧游标直接 422。
        """
        limit = clamp_limit(limit)
        where, params = cursor_where(
            "artifact_id", decode_cursor(cursor, filters=filters)
        )
        archived_sql = ""
        if archived is not None:
            archived_sql = "AND archived = :arch"
            params["arch"] = 1 if archived else 0
        rows = (
            await session.execute(
                text(
                    f"""
                    SELECT artifact_id, library_id, business_node_id,
                           content_id, task_id, version_no, status, archived,
                           file_key, cover_key, ai_label, model_version_id,
                           producer_service, producer_run_id, producer_attempt_id,
                           edit_version_ref, object_id, revision,
                           created_at, updated_at
                      FROM asset_artifact
                     WHERE tenant_id = :t AND business_node_id = :node
                       AND deleted_at IS NULL
                       {archived_sql}
                       {where}
                     ORDER BY created_at DESC, artifact_id DESC
                     LIMIT :lim
                    """
                ),
                {"t": tenant_id, "node": business_node_id, "lim": limit + 1, **params},
            )
        ).mappings().all()
        page = [
            {
                **dict(r),
                "created_at": ensure_utc(r["created_at"]),
                "updated_at": ensure_utc(r["updated_at"]),
            }
            for r in rows
        ]
        return split_page(
            page,
            limit,
            id_of=lambda d: str(d["artifact_id"]),
            created_of=lambda d: d["created_at"],
            filters=filters,
        )

    async def soft_delete(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        artifact_id: str,
        expected_revision: int,
    ) -> None:
        now = datetime.now(UTC)
        result = await session.execute(
            text(
                """
                UPDATE asset_artifact
                   SET deleted_at = :now, status = 'archived',
                       updated_at = :now, revision = revision + 1
                 WHERE tenant_id = :t AND artifact_id = :aid
                   AND revision = :rev AND deleted_at IS NULL
                """
            ),
            {
                "t": tenant_id,
                "aid": artifact_id,
                "rev": expected_revision,
                "now": to_db_naive(now),
            },
        )
        if (result.rowcount or 0) != 1:
            raise ConflictError(message="产物已被修改或不存在")


class ExportRepository:
    """导出记录与导出文件。**按 command_id 幂等**。"""

    async def create_file(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        workspace_id: str,
        library_id: str,
        business_node_id: str,
        object_id: str,
        file_key: str,
        biz_type: str,
        biz_id: str,
        format: str,
        source_service: str,
        source_revision: int,
        size_bytes: int = 0,
        ai_label: bool = False,
        license_snapshot: dict | None = None,
        workflow_run_id: str | None = None,
        expires_at: datetime | None = None,
    ) -> str:
        """登记导出文件，返回 ``export_file_id``。"""
        if size_bytes < 0:
            raise ValidationError(
                message="size_bytes 不能为负", reason=ReasonCode.VALIDATION_FAILED
            )
        fid = _new_id("exf")
        now = datetime.now(UTC)
        await session.execute(
            text(
                """
                INSERT INTO asset_export_file (
                    tenant_id, workspace_id, export_file_id, library_id,
                    biz_type, biz_id, format, file_key, size_bytes, ai_label,
                    created_at, updated_at, revision,
                    object_id, source_service, source_revision,
                    workflow_run_id, expires_at, license_snapshot, business_node_id
                ) VALUES (
                    :t, :w, :fid, :lib,
                    :btype, :bid, :fmt, :fkey, :size, :ai,
                    :now, :now, 1,
                    :oid, :svc, :srev,
                    :wrid, :exp, CAST(:lic AS JSON), :node
                )
                """
            ),
            {
                "t": tenant_id,
                "w": workspace_id,
                "fid": fid,
                "lib": library_id,
                "btype": biz_type,
                "bid": biz_id,
                "fmt": format,
                "fkey": file_key,
                "size": size_bytes,
                "ai": 1 if ai_label else 0,
                "now": to_db_naive(now),
                "oid": object_id,
                "svc": source_service,
                "srev": source_revision,
                "wrid": workflow_run_id,
                "exp": to_db_naive(expires_at) if expires_at else None,
                "lic": _j(license_snapshot or {}),
                "node": business_node_id,
            },
        )
        return fid

    async def create_record(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        workspace_id: str,
        library_id: str,
        business_node_id: str,
        command_id: str,
        operator: str,
        formats: list[str],
        artifact_id: str | None = None,
        content_id: str | None = None,
        export_file_id: str | None = None,
        ai_label: bool = False,
        source_snapshot: dict | None = None,
        authorization_snapshot: dict | None = None,
        status: str = "pending",
    ) -> dict:
        """建导出记录。

        **``command_id`` 唯一**：同一导出请求重复提交只生效一次。
        与产物注册同理——防止用户双击导致重复导出、重复计费。
        """
        existing = (
            await session.execute(
                text(
                    """
                    SELECT record_id, revision FROM asset_export_record
                     WHERE tenant_id = :t AND command_id = :cmd
                     LIMIT 1
                    """
                ),
                {"t": tenant_id, "cmd": command_id},
            )
        ).mappings().first()
        if existing:
            log.info(
                "导出命令重复，返回已有记录",
                extra=log_extra(event_name="asset.export.idempotent"),
            )
            return {
                "record_id": existing["record_id"],
                "idempotent": True,
                "revision": int(existing["revision"]),
            }

        rid = _new_id("exr")
        now = datetime.now(UTC)
        await session.execute(
            text(
                """
                INSERT INTO asset_export_record (
                    tenant_id, workspace_id, record_id, library_id,
                    content_id, artifact_id, formats, ai_label, operator,
                    created_at, updated_at, revision, command_id,
                    export_file_id, source_snapshot, authorization_snapshot,
                    status, business_node_id
                ) VALUES (
                    :t, :w, :rid, :lib,
                    :cid, :aid, CAST(:fmts AS JSON), :ai, :op,
                    :now, :now, 1, :cmd,
                    :fid, CAST(:src AS JSON), CAST(:auth AS JSON),
                    :status, :node
                )
                """
            ),
            {
                "t": tenant_id,
                "w": workspace_id,
                "rid": rid,
                "lib": library_id,
                "cid": content_id,
                "aid": artifact_id,
                "fmts": _j(formats),
                "ai": 1 if ai_label else 0,
                "op": operator,
                "now": to_db_naive(now),
                "cmd": command_id,
                "fid": export_file_id,
                "src": _j(source_snapshot or {}),
                "auth": _j(authorization_snapshot or {}),
                "status": status,
                "node": business_node_id,
            },
        )
        return {"record_id": rid, "idempotent": False, "revision": 1}

    async def get_file(
        self, session: AsyncSession, *, tenant_id: str, export_file_id: str
    ) -> dict | None:
        """读一条导出文件行（`PL-11` 要回 ``file_key`` 与 ``size_bytes``）。

        **只读**：签名下载的元数据来自这里，URL 本身不落库（`AS-27`）。
        """
        row = (
            await session.execute(
                text(
                    """
                    SELECT tenant_id, workspace_id, export_file_id, library_id,
                           biz_type, biz_id, format, file_key, size_bytes,
                           ai_label, created_at, updated_at, revision,
                           object_id, source_service, source_revision,
                           workflow_run_id, expires_at, business_node_id
                      FROM asset_export_file
                     WHERE tenant_id = :t AND export_file_id = :fid
                     LIMIT 1
                    """
                ),
                {"t": tenant_id, "fid": export_file_id},
            )
        ).mappings().first()
        return None if row is None else dict(row)

    async def get_record(
        self, session: AsyncSession, *, tenant_id: str, record_id: str
    ) -> dict | None:
        row = (
            await session.execute(
                text(
                    """
                    SELECT tenant_id, workspace_id, record_id, library_id,
                           content_id, artifact_id, formats, ai_label, operator,
                           created_at, updated_at, revision, command_id,
                           export_file_id, source_snapshot, authorization_snapshot,
                           status, business_node_id
                      FROM asset_export_record
                     WHERE tenant_id = :t AND record_id = :rid
                     LIMIT 1
                    """
                ),
                {"t": tenant_id, "rid": record_id},
            )
        ).mappings().first()
        if not row:
            return None
        d = dict(row)
        for k in ("formats", "source_snapshot", "authorization_snapshot"):
            d[k] = _json_out(d[k])
        d["created_at"] = ensure_utc(d["created_at"])
        d["updated_at"] = ensure_utc(d["updated_at"])
        return d

    async def get_record_by_command_id(
        self, session: AsyncSession, *, tenant_id: str, command_id: str
    ) -> dict | None:
        """按 ``(tenant_id, command_id)`` 找导出记录。

        命中 ``uk_export_record_edcad8c``。`PL-08` 的导出 run 靠它回到自己的
        导出记录：``{module}_workflow_run`` 没有业务载荷列，而 ``command_id``
        在两边是同一个幂等键。
        """
        row = (
            await session.execute(
                text(
                    """
                    SELECT record_id
                      FROM asset_export_record
                     WHERE tenant_id = :t AND command_id = :cmd
                     LIMIT 1
                    """
                ),
                {"t": tenant_id, "cmd": command_id},
            )
        ).mappings().first()
        if not row:
            return None
        return await self.get_record(
            session, tenant_id=tenant_id, record_id=str(row["record_id"])
        )

    async def mark_completed(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        record_id: str,
        export_file_id: str,
        expected_revision: int,
    ) -> None:
        """把导出记录从 ``pending`` 推进到 ``completed`` 并挂上文件（`UE-export-01`）。

        **这是 AS-28「只建 pending 永不推进」的补丁**：没有它，客户端拿到
        ``202 accepted=True`` + ``record_id`` 之后就永远等不到文件，也无法查进度——
        受理即静默丢失，而 `test_as28_export_stays_pending` 曾把这个状态当成
        「设计如此」。

        CAS 只在 ``status='pending'`` 时成立：重复执行器并发跑同一记录时，
        后来者抛 409 而不是覆盖（导出是幂等的，但**不允许两个执行器同时写**）。
        """
        from sparkrise.common.db_cas import CasSpec, cas_update

        spec = CasSpec(
            table="asset_export_record",
            scope={"tenant_id": tenant_id, "record_id": record_id},
            assignments={"status": "completed", "export_file_id": export_file_id},
            extra_where=["status = 'pending'"],
        )
        await cas_update(
            session, spec, expected_revision=expected_revision,
            conflict_message="导出记录不是 pending 状态（可能已被其它执行器完成）",
        )

    async def mark_failed(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        record_id: str,
        expected_revision: int,
    ) -> None:
        """把导出记录标为 ``failed``（执行器出错时调用，避免记录永远挂 pending）。"""
        from sparkrise.common.db_cas import CasSpec, cas_update

        spec = CasSpec(
            table="asset_export_record",
            scope={"tenant_id": tenant_id, "record_id": record_id},
            assignments={"status": "failed"},
            extra_where=["status = 'pending'"],
        )
        await cas_update(
            session, spec, expected_revision=expected_revision,
            conflict_message="导出记录不是 pending 状态",
        )


class AssetReferenceRepository:
    """素材引用关系。**双向修订绑定**。"""

    async def create(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        workspace_id: str,
        library_id: str,
        business_node_id: str,
        resource_type: str,
        resource_id: str,
        resource_revision: int,
        consumer_service: str,
        consumer_type: str,
        consumer_id: str,
        consumer_revision: int,
        purpose: str,
        resource_snapshot: dict | None = None,
        source_version_id: str | None = None,
        status: str = "active",
    ) -> dict:
        """建引用。

        唯一键含**两侧修订号**：同一对 (resource, consumer) 的不同修订
        是**不同记录**。含义：「第 3 版素材被第 2 版产物引用」
        与「第 4 版素材被第 2 版产物引用」是两条独立关系。

        ``resource_snapshot_hash`` 是资源快照的 sha256——
        用于验证「引用时资源是什么样」。

        **并发一致性（R1）**：先经 ``db_cas.lock_row`` 锁 ``asset_library``
        库根（与清空/恢复同一锁顺序），再对 ``resource_type='asset'`` 的
        active 引用复核素材仍存在、未软删且不在清理中；只锁库根不锁主档，
        避免与清理路径反向等待死锁。
        """
        if status not in REFERENCE_STATUS:
            raise ValidationError(
                message=f"非法引用状态 {status}",
                reason=ReasonCode.VALIDATION_FAILED,
            )
        # 锁顺序第一环：与清空回收站/恢复/彻底删除共用库根锁（asset_library
        # -> asset_asset -> asset_object_manifest -> asset_asset_reference）。
        # 不拿主档锁，避免与清理路径形成反向等待死锁；同事务重复加锁在
        # MySQL 下是可重入的，调用方已持锁时不会自锁。
        library_row = await lock_row(
            session,
            table="asset_library",
            scope={"tenant_id": tenant_id, "library_id": library_id},
        )
        if library_row is None:
            raise ConflictError(message="素材库不存在或不在当前租户范围，不能登记引用")
        snapshot = resource_snapshot or {}
        rhash = hashlib.sha256(_j(snapshot).encode("utf-8")).digest()

        existing = (
            await session.execute(
                text(
                    """
                    SELECT reference_id, revision FROM asset_asset_reference
                     WHERE tenant_id = :t AND resource_type = :rt
                       AND resource_id = :rid AND resource_revision = :rrev
                       AND consumer_service = :csvc AND consumer_id = :cid
                       AND consumer_revision = :crev AND purpose = :p
                     LIMIT 1
                    """
                ),
                {
                    "t": tenant_id,
                    "rt": resource_type,
                    "rid": resource_id,
                    "rrev": resource_revision,
                    "csvc": consumer_service,
                    "cid": consumer_id,
                    "crev": consumer_revision,
                    "p": purpose,
                },
            )
        ).mappings().first()
        if existing:
            return {
                "reference_id": existing["reference_id"],
                "idempotent": True,
                "revision": int(existing["revision"]),
            }

        # 复核资源仍可被引用：已软删（在回收站）或已下清理指令的素材
        # 不允许新建 active 引用，否则 GC 删对象后引用会指向空对象。
        # 只做只读 SELECT 不再锁主档——本方法只持库根锁 + 写本表。
        if status == "active" and resource_type == "asset":
            asset_row = (
                await session.execute(
                    text(
                        """
                        SELECT status, deleted_at
                          FROM asset_asset
                         WHERE tenant_id = :t AND asset_id = :aid
                         LIMIT 1
                        """
                    ),
                    {"t": tenant_id, "aid": resource_id},
                )
            ).mappings().first()
            if (
                asset_row is None
                or asset_row.get("deleted_at") is not None
                or str(asset_row.get("status")) in {"deleting", "deleted"}
            ):
                raise ConflictError(
                    message="素材已删除或正在清理，不能新建活跃引用"
                )

        ref_id = _new_id("ref")
        now = datetime.now(UTC)
        await session.execute(
            text(
                """
                INSERT INTO asset_asset_reference (
                    reference_id, tenant_id, workspace_id, library_id,
                    resource_type, resource_id, resource_revision,
                    source_version_id, consumer_service, consumer_type,
                    consumer_id, consumer_revision, purpose, status,
                    release_event_id, created_at, updated_at, revision,
                    resource_snapshot_hash, business_node_id
                ) VALUES (
                    :ref, :t, :w, :lib,
                    :rtype, :rid, :rrev,
                    :sver, :csvc, :ctype,
                    :cid, :crev, :p, :status,
                    NULL, :now, :now, 1,
                    :rhash, :node
                )
                """
            ),
            {
                "ref": ref_id,
                "t": tenant_id,
                "w": workspace_id,
                "lib": library_id,
                "rtype": resource_type,
                "rid": resource_id,
                "rrev": resource_revision,
                "sver": source_version_id,
                "csvc": consumer_service,
                "ctype": consumer_type,
                "cid": consumer_id,
                "crev": consumer_revision,
                "p": purpose,
                "status": status,
                "now": to_db_naive(now),
                "rhash": rhash,
                "node": business_node_id,
            },
        )
        return {"reference_id": ref_id, "idempotent": False, "revision": 1}

    async def release(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        reference_id: str,
        expected_revision: int,
        release_event_id: str | None = None,
    ) -> None:
        """释放引用（消费者不再持有）。"""
        now = datetime.now(UTC)
        result = await session.execute(
            text(
                """
                UPDATE asset_asset_reference
                   SET status = 'released', release_event_id = :ev,
                       updated_at = :now, revision = revision + 1
                 WHERE tenant_id = :t AND reference_id = :ref
                   AND revision = :rev AND status = 'active'
                """
            ),
            {
                "t": tenant_id,
                "ref": reference_id,
                "rev": expected_revision,
                "ev": release_event_id,
                "now": to_db_naive(now),
            },
        )
        if (result.rowcount or 0) != 1:
            raise ConflictError(message="引用已被修改或不是 active 状态")

    async def list_by_resource(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        resource_type: str,
        resource_id: str,
        active_only: bool = True,
        limit: int = 100,
    ) -> list[dict]:
        """查某资源被哪些消费者引用（**删除前的前置检查**）。

        `26` 的设计意图：删除素材前必须确认没有产物在引用，
        否则产物会变成「悬空引用」。
        """
        cond = "AND status = 'active'" if active_only else ""
        rows = (
            await session.execute(
                text(
                    f"""
                    SELECT reference_id, resource_type, resource_id,
                           resource_revision, consumer_service, consumer_type,
                           consumer_id, consumer_revision, purpose, status, revision
                      FROM asset_asset_reference
                     WHERE tenant_id = :t AND resource_type = :rt
                       AND resource_id = :rid {cond}
                     ORDER BY created_at DESC
                     LIMIT :lim
                    """
                ),
                {
                    "t": tenant_id,
                    "rt": resource_type,
                    "rid": resource_id,
                    "lim": limit,
                },
            )
        ).mappings().all()
        return [dict(r) for r in rows]

    async def has_active_references(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        resource_type: str,
        resource_id: str,
    ) -> bool:
        row = (
            await session.execute(
                text(
                    """
                    SELECT 1 FROM asset_asset_reference
                     WHERE tenant_id = :t AND resource_type = :rt
                       AND resource_id = :rid AND status = 'active'
                     LIMIT 1
                    """
                ),
                {"t": tenant_id, "rt": resource_type, "rid": resource_id},
            )
        ).first()
        return row is not None


class AssetLicenseRepository:
    """素材版本许可。**按 (asset_version_id, license_version) 版本化**。"""

    async def create(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        workspace_id: str,
        asset_version_id: str,
        rights_holder: str,
        commercial: bool = True,
        valid_from: datetime | None = None,
        valid_until: datetime | None = None,
        channels: list[str] | None = None,
        evidence_object_id: str | None = None,
        status: str = "pending",
    ) -> dict:
        """建许可（版本号自动 +1）。

        **许可版本化而非覆盖**：改许可条款要新建版本。
        原因：历史产物可能已按旧许可发布，覆盖会让"当时是否有权使用"
        变得不可查。

        ``valid_until`` 为空表示**无期限**（与头像的 ``auth_expire`` 必需不同——
        素材可以永久授权，肖像权不行）。
        """
        if status not in LICENSE_STATUS:
            raise ValidationError(
                message=f"非法许可状态 {status}",
                reason=ReasonCode.VALIDATION_FAILED,
            )
        if valid_from and valid_until and valid_until <= valid_from:
            raise ValidationError(
                message="valid_until 必须晚于 valid_from",
                reason=ReasonCode.VALIDATION_FAILED,
            )
        if not rights_holder.strip():
            raise ValidationError(
                message="rights_holder 不能为空",
                reason=ReasonCode.VALIDATION_FAILED,
            )

        cur = (
            await session.execute(
                text(
                    """
                    SELECT COALESCE(MAX(license_version), 0)
                      FROM asset_asset_license
                     WHERE tenant_id = :t AND asset_version_id = :av
                    """
                ),
                {"t": tenant_id, "av": asset_version_id},
            )
        ).scalar_one()

        lid = _new_id("lic")
        now = datetime.now(UTC)
        await session.execute(
            text(
                """
                INSERT INTO asset_asset_license (
                    license_id, tenant_id, workspace_id, asset_version_id,
                    license_version, commercial, valid_from, valid_until,
                    channels, rights_holder, evidence_object_id, status,
                    created_at, updated_at, revision
                ) VALUES (
                    :lid, :t, :w, :av,
                    :ver, :comm, :vf, :vu,
                    CAST(:ch AS JSON), :holder, :ev, :status,
                    :now, :now, 1
                )
                """
            ),
            {
                "lid": lid,
                "t": tenant_id,
                "w": workspace_id,
                "av": asset_version_id,
                "ver": int(cur) + 1,
                "comm": 1 if commercial else 0,
                "vf": to_db_naive(valid_from) if valid_from else None,
                "vu": to_db_naive(valid_until) if valid_until else None,
                "ch": _j(channels or []),
                "holder": rights_holder,
                "ev": evidence_object_id,
                "status": status,
                "now": to_db_naive(now),
            },
        )
        return {
            "license_id": lid,
            "license_version": int(cur) + 1,
        }

    async def get_active(
        self, session: AsyncSession, *, tenant_id: str, asset_version_id: str
    ) -> dict | None:
        """取当前生效的许可（最新版本且未过期）。"""
        row = (
            await session.execute(
                text(
                    """
                    SELECT license_id, asset_version_id, license_version,
                           commercial, valid_from, valid_until, channels,
                           rights_holder, evidence_object_id, status, revision
                      FROM asset_asset_license
                     WHERE tenant_id = :t AND asset_version_id = :av
                       AND status = 'valid'
                     ORDER BY license_version DESC
                     LIMIT 1
                    """
                ),
                {"t": tenant_id, "av": asset_version_id},
            )
        ).mappings().first()
        if not row:
            return None
        d = dict(row)
        d["channels"] = _json_out(d["channels"])
        d["valid_from"] = ensure_utc(d["valid_from"])
        d["valid_until"] = ensure_utc(d["valid_until"])
        return d

    async def get_by_id(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        asset_version_id: str,
        license_id: str,
    ) -> dict | None:
        """按 id 取许可（不限状态，用于建版后回读与审核定位）。"""
        row = (
            await session.execute(
                text(
                    """
                    SELECT license_id, asset_version_id, license_version,
                           commercial, valid_from, valid_until, channels,
                           rights_holder, evidence_object_id, status, revision
                      FROM asset_asset_license
                     WHERE tenant_id = :t AND asset_version_id = :av
                       AND license_id = :lid
                     LIMIT 1
                    """
                ),
                {"t": tenant_id, "av": asset_version_id, "lid": license_id},
            )
        ).mappings().first()
        if not row:
            return None
        d = dict(row)
        d["channels"] = _json_out(d["channels"])
        d["valid_from"] = ensure_utc(d["valid_from"])
        d["valid_until"] = ensure_utc(d["valid_until"])
        return d

    async def transition_status(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        asset_version_id: str,
        license_id: str,
        from_status: str,
        to_status: str,
        expected_revision: int,
    ) -> dict | None:
        """状态 CAS 转换（审核：``pending`` → ``valid``/``revoked``）。

        同时校验 ``status=from_status`` 与 ``revision=expected_revision``，
        任一不匹配返回 ``None``（调用方据此报 404/409），避免并发覆盖。
        """
        if to_status not in LICENSE_STATUS:
            raise ValidationError(
                message=f"非法许可状态 {to_status}",
                reason=ReasonCode.VALIDATION_FAILED,
            )
        now = datetime.now(UTC)
        result = await session.execute(
            text(
                """
                UPDATE asset_asset_license
                   SET status = :to_status, updated_at = :now,
                       revision = revision + 1
                 WHERE tenant_id = :t AND asset_version_id = :av
                   AND license_id = :lid AND status = :from_status
                   AND revision = :expected_revision
                """
            ),
            {
                "to_status": to_status,
                "now": to_db_naive(now),
                "t": tenant_id,
                "av": asset_version_id,
                "lid": license_id,
                "from_status": from_status,
                "expected_revision": expected_revision,
            },
        )
        if result.rowcount != 1:
            return None
        return await self.get_by_id(
            session,
            tenant_id=tenant_id,
            asset_version_id=asset_version_id,
            license_id=license_id,
        )

    async def check_usable(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        asset_version_id: str,
        channel: str | None = None,
        at: datetime | None = None,
    ) -> dict:
        """校验某版本在某渠道/某时刻是否可用。

        返回 ``{"usable": bool, "reason": str, "license": ...}``。

        **这是商业化的核心判定**：
        - 无许可 → 不可用
        - 许可失效（过期/撤销）→ 不可用
        - 有期限且已过期 → 不可用
        - 指定渠道但渠道不在许可内 → 不可用
        """
        lic = await self.get_active(
            session, tenant_id=tenant_id, asset_version_id=asset_version_id
        )
        if lic is None:
            return {"usable": False, "reason": "no_active_license", "license": None}
        if lic["status"] != "valid":
            return {"usable": False, "reason": f"license_{lic['status']}", "license": lic}

        now = at or datetime.now(UTC)
        if lic["valid_from"] and now < lic["valid_from"]:
            return {"usable": False, "reason": "not_yet_valid", "license": lic}
        if lic["valid_until"] and now > lic["valid_until"]:
            return {"usable": False, "reason": "expired", "license": lic}

        ch_list = lic["channels"] or []
        if channel is not None and ch_list and channel not in ch_list:
            return {"usable": False, "reason": "channel_not_allowed", "license": lic}

        return {"usable": True, "reason": "ok", "license": lic}


class ModelAccessPolicyRepository:
    """模型准入策略（按作用域 + 阶段）。**只存不判**（判定在 ai 模块）。

    ## 真实 DDL 的三个关键列（我第一版写错了）

    | 列 | 类型 | 含义 |
    | --- | --- | --- |
    | ``policy_version`` | ``BIGINT UNSIGNED`` **NOT NULL** | 策略版本（改动递增） |
    | ``is_default`` | ``TINYINT`` NOT NULL DEFAULT 0 | **是否该作用域的默认策略** |
    | ``default_stage`` | ``VARCHAR(32)`` **可空** | 默认**阶段名**（不是布尔！） |

    **我第一版把 ``default_stage`` 当成 ``tinyint``（布尔）写入**——
    这是类型错误，语义完全错了：
    ``default_stage`` 存的是「默认阶段是哪个」（如 ``'production'``），
    而「是否默认」由 ``is_default`` 表达。

    两个唯一键对应两种"默认"：
    - ``uk (tenant, scope_key, model_version_id, stage)`` —— 同模型同阶段唯一
    - ``uk (tenant, scope_key, default_stage)`` —— **一个作用域只能有一个默认阶段**
    """

    async def upsert(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        workspace_id: str,
        model_version_id: str,
        stage: str,
        scope_key: str,
        enabled: bool = True,
        policy_version: int = 1,
        is_default: bool = False,
        default_stage: str | None = None,
        budget_policy_ref: str | None = None,
        library_id: str | None = None,
        business_node_id: str | None = None,
    ) -> dict:
        """建或更新准入策略。

        ``stage`` 与 ``default_stage`` 都是**阶段名**（如 ``production``），
        不是布尔。``is_default`` 才表示"是否默认策略"。
        """
        if not model_version_id.strip():
            raise ValidationError(
                message="model_version_id 不能为空",
                reason=ReasonCode.VALIDATION_FAILED,
            )
        if not stage.strip():
            raise ValidationError(
                message="stage 不能为空", reason=ReasonCode.VALIDATION_FAILED
            )
        if len(stage) > 32:
            raise ValidationError(
                message="stage 超过 32 字符", reason=ReasonCode.VALIDATION_FAILED
            )
        if default_stage is not None and len(default_stage) > 32:
            raise ValidationError(
                message="default_stage 超过 32 字符",
                reason=ReasonCode.VALIDATION_FAILED,
            )
        if not scope_key.strip() or len(scope_key) > 191:
            raise ValidationError(
                message="scope_key 非法", reason=ReasonCode.VALIDATION_FAILED
            )
        if policy_version < 1:
            raise ValidationError(
                message="policy_version 必须 >= 1",
                reason=ReasonCode.VALIDATION_FAILED,
            )

        cur = (
            await session.execute(
                text(
                    """
                    SELECT policy_id, revision FROM asset_model_access_policy
                     WHERE tenant_id = :t AND scope_key = :sk
                       AND model_version_id = :mv AND stage = :st
                     LIMIT 1
                    """
                ),
                {"t": tenant_id, "sk": scope_key, "mv": model_version_id, "st": stage},
            )
        ).mappings().first()

        now = datetime.now(UTC)
        if cur is not None:
            await session.execute(
                text(
                    """
                    UPDATE asset_model_access_policy
                       SET enabled = :en, is_default = :ds,
                           default_stage = :dstg,
                           budget_policy_ref = :bpr,
                           policy_version = policy_version + 1,
                           updated_at = :now, revision = revision + 1
                     WHERE tenant_id = :t AND policy_id = :pid
                    """
                ),
                {
                    "t": tenant_id,
                    "pid": cur["policy_id"],
                    "en": 1 if enabled else 0,
                    "ds": 1 if is_default else 0,
                    "dstg": default_stage,
                    "bpr": budget_policy_ref,
                    "now": to_db_naive(now),
                },
            )
            return {
                "policy_id": cur["policy_id"],
                "revision": int(cur["revision"]) + 1,
                "created": False,
            }

        pid = _new_id("pol")
        await session.execute(
            text(
                """
                INSERT INTO asset_model_access_policy (
                    policy_id, tenant_id, workspace_id, library_id,
                    model_version_id, stage, enabled, budget_policy_ref,
                    policy_version, scope_key, created_at, updated_at,
                    revision, is_default, default_stage, business_node_id
                ) VALUES (
                    :pid, :t, :w, :lib,
                    :mv, :st, :en, :bpr,
                    :pv, :sk, :now, :now,
                    1, :ds, :dstg, :node
                )
                """
            ),
            {
                "pid": pid,
                "t": tenant_id,
                "w": workspace_id,
                "lib": library_id,
                "mv": model_version_id,
                "st": stage,
                "en": 1 if enabled else 0,
                "bpr": budget_policy_ref,
                "pv": policy_version,
                "sk": scope_key,
                "now": to_db_naive(now),
                "ds": 1 if is_default else 0,
                "dstg": default_stage,
                "node": business_node_id,
            },
        )
        return {"policy_id": pid, "revision": 1, "created": True}

    async def is_enabled(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        model_version_id: str,
        stage: str,
        scope_key: str,
    ) -> bool:
        """查是否允许（**只读策略，不做业务判定**）。"""
        row = (
            await session.execute(
                text(
                    """
                    SELECT enabled FROM asset_model_access_policy
                     WHERE tenant_id = :t AND scope_key = :sk
                       AND model_version_id = :mv AND stage = :st
                     LIMIT 1
                    """
                ),
                {"t": tenant_id, "sk": scope_key, "mv": model_version_id, "st": stage},
            )
        ).scalar()
        return bool(row) if row is not None else False

    async def resolve_default_stage(
        self, session: AsyncSession, *, tenant_id: str, scope_key: str
    ) -> str | None:
        """取该作用域的默认阶段名。

        依据 ``uk (tenant, scope_key, default_stage)``——
        一个作用域只能有一个默认阶段。
        """
        row = (
            await session.execute(
                text(
                    """
                    SELECT default_stage FROM asset_model_access_policy
                     WHERE tenant_id = :t AND scope_key = :sk
                       AND default_stage IS NOT NULL AND is_default = 1
                     LIMIT 1
                    """
                ),
                {"t": tenant_id, "sk": scope_key},
            )
        ).scalar()
        return str(row) if row else None

    async def list_by_scope(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        scope_key: str,
        stage: str | None = None,
        cursor: str | None = None,
        limit: int = 50,
    ) -> tuple[list[dict], str | None]:
        """列某作用域下的准入策略（`AS-22` GET）。

        作用域由服务端算成 ``scope_key``（如 ``library:<id>``），**不接受客户端传**：
        客户端能选作用域，就等于能给任意租户写准入策略（`24` §2）。

        ``stage`` 非空时只列该阶段的策略——前端按阶段分栏展示时
        只关心当前阶段，全量拉回来再过滤等于把分页做在浏览器里。

        ## 游标

        ``"<created_at ISO>|<policy_id>"`` 是**不透明游标，前端不得解析或构造，
        只能原样回传**。
        """
        limit = clamp_limit(limit)
        where, params = cursor_where("policy_id", decode_cursor(cursor))
        stage_filter = ""
        if stage is not None:
            stage_filter = "AND stage = :stage"
            params["stage"] = stage
        rows = (
            await session.execute(
                text(
                    f"""
                    SELECT policy_id, scope_key, model_version_id, stage,
                           enabled, is_default, default_stage, budget_policy_ref,
                           policy_version, business_node_id,
                           created_at, updated_at, revision
                      FROM asset_model_access_policy
                     WHERE tenant_id = :t AND scope_key = :sk
                       {stage_filter}
                       {where}
                     ORDER BY created_at DESC, policy_id DESC
                     LIMIT :lim
                    """
                ),
                {"t": tenant_id, "sk": scope_key, "lim": limit + 1, **params},
            )
        ).mappings().all()
        items = [
            {
                **dict(r),
                # TINYINT 读回来是 0/1，直接进 JSON 会变成数字而不是布尔
                "enabled": bool(r["enabled"]),
                "is_default": bool(r["is_default"]),
                "policy_version": int(r["policy_version"]),
                "created_at": ensure_utc(r["created_at"]),
                "updated_at": ensure_utc(r["updated_at"]),
            }
            for r in rows
        ]
        return split_page(
            items,
            limit,
            id_of=lambda d: str(d["policy_id"]),
            created_of=lambda d: d["created_at"],
        )
