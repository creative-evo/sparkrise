"""asset 仓储（素材库 / 素材 / 版本）。**只碰 asset_ 前缀表**。

依据：
- `25` §2：禁止跨模块 SQL；每模块独立 UoW
- `26` §2.3：**指针后置**——先插主档、插版本、再更新 ``current_version_id``
- `26` §2.1：``DATETIME(6)`` 存 UTC，读取边界补时区（`ensure_utc`）
- `31` §15：写操作需 ``If-Match: revision``（CAS）

## 三条实现要点

1. **所有时间列经 `ensure_utc` 补时区**
   这是 WL-130 踩过的坑：MySQL ``DATETIME`` 读回 naive，与 aware 比较抛
   ``TypeError``。本模块每处读取都走 ``ensure_utc``。

2. **JSON 列往返**
   ``tags``/``ai_tags`` 等是 ``JSON NOT NULL``。写入用 ``CAST(:x AS JSON)``，
   读取时 MySQL 驱动会返回已解析的 list（pymysql 返回 str，需兼容）。

3. **软删除释放唯一键**
   ``asset_library.active_name`` 是唯一键的一部分；软删除时必须置 NULL，
   否则同名库删了也建不了。
"""

from __future__ import annotations

import hashlib
import json
import secrets
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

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
from sparkrise.modules.asset.domain.entities import (
    Asset,
    AssetStatus,
    AssetVersion,
    Library,
    LibraryStatus,
    RightsStatus,
)
from sparkrise.modules.asset.infrastructure.persistence.pagination import (
    clamp_limit,
    cursor_where,
    decode_cursor,
    split_page,
)

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

log = get_logger("asset.repo")

#: 本仓储允许访问的表（全部 asset_ 前缀）
ALLOWED_TABLES = frozenset(
    {
        "asset_library",
        "asset_asset",
        "asset_business_node",
        "asset_object_location",
        "asset_object_transfer",
        "asset_asset_version",
        "asset_category",
        "asset_business_node",
        "asset_object_manifest",
        # 索引同步（WL-152 新增）
        "asset_index_sync_task",
        "asset_index_version",
        # 节点详情/列表要判断「这个节点是 company 还是 brand/product」（AS-32/33）。
        # 三张档案表都属 asset 模块，只读不出模块。
        "asset_brand_profile",
        "asset_company_profile",
        "asset_product_profile",
        # 节点子树素材计数（AS-32/33 的 asset_count）走闭包表：
        # 它是 asset 域自己的派生表，同样只读不出模块。
        "asset_business_node_closure",
        # 删除/恢复/引用登记共用库根锁的锁顺序守卫；GC 复核要确认没有活跃引用
        "asset_asset_reference",
    }
)


def _new_id(prefix: str) -> str:
    return f"{prefix}_{secrets.token_hex(12)}"


#: `AS-10` PATCH 允许原地改的元数据列（白名单；其余列各有自己的状态机）
#:
#: ``project_tags`` 与 ``tags`` 同类（``JSON NOT NULL`` 字符串数组），
#: 在 DDL 注释里就是「项目标签分类ID列表」。原白名单漏了它，
#: 于是 `/assets` 详情面板的标签勾选一律 422（台账 `UE-asset-02`）。
_ASSET_METADATA_COLUMNS: frozenset[str] = frozenset(
    {"tags", "project_tags", "category_id", "license", "auth_expire", "channels"}
)

#: 其中需要 ``CAST(... AS JSON)`` 的列
_ASSET_METADATA_JSON_COLUMNS: frozenset[str] = frozenset(
    {"tags", "channels", "project_tags"}
)

#: 主档的完整列投影（`AS-40` 的两次「查已有」与 ``get`` 必须同一组列，
#: 否则同一行在不同读路径上会长得不一样）
_ASSET_COLUMNS = """
    tenant_id, workspace_id, asset_id, library_id, category_id,
    asset_type, file_key, sha256, size_bytes, duration_sec,
    tags, ai_tags, status, version, uploader, license,
    auth_expire, channels, commercial, angles_3d, project_tags,
    degraded, error_code, deleted_at, created_at, updated_at,
    revision, current_version_id, rights_status, business_node_id
"""

#: `AS-05` PATCH 允许原地改的列。**只有状态与说明**——
#: ``library_name``/``active_name`` 是唯一键的一部分（改名要重算归一值并查重），
#: ``deleted_at`` 属软删路径（`AS-05`「停用与软删分开」）。
_LIBRARY_PATCH_COLUMNS: frozenset[str] = frozenset({"status", "description"})


def _json_list(raw) -> tuple[str, ...]:  # type: ignore[no-untyped-def]
    """把 JSON 列读成 tuple。兼容 pymysql 返回 str 的情况。"""
    if raw is None:
        return ()
    if isinstance(raw, (list, tuple)):
        return tuple(str(x) for x in raw)
    if isinstance(raw, (bytes, bytearray)):
        raw = raw.decode("utf-8", "replace")
    if isinstance(raw, str):
        try:
            val = json.loads(raw)
            if isinstance(val, list):
                return tuple(str(x) for x in val)
        except Exception:  # noqa: BLE001
            pass
    return ()


def _json_obj(raw) -> dict | None:  # type: ignore[no-untyped-def]
    if raw is None:
        return None
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, (bytes, bytearray)):
        raw = raw.decode("utf-8", "replace")
    if isinstance(raw, str):
        try:
            v = json.loads(raw)
            return v if isinstance(v, dict) else None
        except Exception:  # noqa: BLE001
            return None
    return None


def normalize_name(name: str) -> str:
    """`26` §2.1：NFKC + 去首尾空白 + casefold。

    **超长直接拒绝，不截断**（原文：「归一结果超字段长度时拒绝，不截断」）。
    """
    import unicodedata

    out = unicodedata.normalize("NFKC", name).strip().casefold()
    if len(out) > 255:
        raise ValidationError(
            message="名称归一后超过 255 字符",
            reason=ReasonCode.VALIDATION_FAILED,
        )
    return out


class LibraryRepository:
    """素材库读写。"""

    async def create(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        workspace_id: str,
        library_name: str,
        description: str | None = None,
    ) -> Library:
        """创建素材库。

        名称归一后唯一；同 ``(tenant, workspace, active_name)`` 重复会被
        DDL 的唯一索引拒绝，这里预检并给友好错误。
        """
        lid = _new_id("lib")
        now = datetime.now(UTC)
        active = normalize_name(library_name)

        exists = (
            await session.execute(
                text(
                    """
                    SELECT 1 FROM asset_library
                     WHERE tenant_id = :t AND workspace_id = :w
                       AND active_name = :a
                     LIMIT 1
                    """
                ),
                {"t": tenant_id, "w": workspace_id, "a": active},
            )
        ).first()
        if exists:
            raise ConflictError(message="同名素材库已存在")

        await session.execute(
            text(
                """
                INSERT INTO asset_library (
                    tenant_id, workspace_id, library_id, library_name,
                    description, status, created_at, updated_at, revision,
                    deleted_at, active_name
                ) VALUES (
                    :t, :w, :lid, :name,
                    :desc, :status, :now, :now, 1,
                    NULL, :active
                )
                """
            ),
            {
                "t": tenant_id,
                "w": workspace_id,
                "lid": lid,
                "name": library_name,
                "desc": description,
                "status": LibraryStatus.ENABLED.value,
                "now": to_db_naive(now),
                "active": active,
            },
        )
        log.info("素材库已创建", extra=log_extra(event_name="asset.library.created"))
        return Library(
            tenant_id=tenant_id,
            workspace_id=workspace_id,
            library_id=lid,
            library_name=library_name,
            status=LibraryStatus.ENABLED,
            created_at=now,
            updated_at=now,
            revision=1,
            description=description,
            deleted_at=None,
            active_name=active,
        )

    async def get(
        self, session: AsyncSession, *, tenant_id: str, library_id: str
    ) -> Library | None:
        row = (
            await session.execute(
                text(
                    """
                    SELECT tenant_id, workspace_id, library_id, library_name,
                           description, status, created_at, updated_at, revision,
                           deleted_at, active_name
                      FROM asset_library
                     WHERE tenant_id = :t AND library_id = :lid
                     LIMIT 1
                    """
                ),
                {"t": tenant_id, "lid": library_id},
            )
        ).mappings().first()
        return _row_to_library(row) if row else None

    async def list_by_tenant(
        self, session: AsyncSession, *, tenant_id: str
    ) -> list[Library]:
        """列出租户内所有未软删的库（跨模块只读查询用，如邀请领取补种库级授权）。"""
        rows = (
            await session.execute(
                text(
                    """
                    SELECT tenant_id, workspace_id, library_id, library_name,
                           description, status, created_at, updated_at, revision,
                           deleted_at, active_name
                      FROM asset_library
                     WHERE tenant_id = :t AND deleted_at IS NULL
                     ORDER BY created_at, library_id
                    """
                ),
                {"t": tenant_id},
            )
        ).mappings().all()
        return [_row_to_library(r) for r in rows]

    async def soft_delete(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        library_id: str,
        expected_revision: int,
    ) -> None:
        """软删除。**释放 active_name** 以让同名库可重建。"""
        now = datetime.now(UTC)
        result = await session.execute(
            text(
                """
                UPDATE asset_library
                   SET deleted_at = :now,
                       active_name = NULL,
                       updated_at = :now,
                       revision = revision + 1
                 WHERE tenant_id = :t AND library_id = :lid
                   AND revision = :rev AND deleted_at IS NULL
                """
            ),
            {
                "t": tenant_id,
                "lid": library_id,
                "rev": expected_revision,
                "now": to_db_naive(now),
            },
        )
        if (result.rowcount or 0) != 1:
            raise ConflictError(message="素材库已被修改或不存在，请刷新后重试")

    async def find_by_name(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        workspace_id: str,
        library_name: str,
    ) -> Library | None:
        """按归一后的名称查已存在的库（**开通幂等**用）。

        `AS-04` POST 用 ``create()`` 的预检把重名拦成 409，那是**客户**语义
        （同名的第二次提交是错误）。开通流程相反：重复执行是常态，
        必须查得到原库并原样复用，否则「重跑一次开通」就会 409。
        唯一键 ``uk (tenant, workspace, active_name)`` 保证这里最多一行。
        """
        row = (
            await session.execute(
                text(
                    """
                    SELECT tenant_id, workspace_id, library_id, library_name,
                           description, status, created_at, updated_at, revision,
                           deleted_at, active_name
                      FROM asset_library
                     WHERE tenant_id = :t AND workspace_id = :w
                       AND active_name = :a AND deleted_at IS NULL
                     LIMIT 1
                    """
                ),
                {
                    "t": tenant_id,
                    "w": workspace_id,
                    "a": normalize_name(library_name),
                },
            )
        ).mappings().first()
        return _row_to_library(row) if row else None

    async def list_by_tenant(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        cursor: str | None = None,
        limit: int = 50,
    ) -> tuple[list[Library], str | None]:
        """列本租户的素材库（`AS-04`）。

        ## 为什么按 ``created_at + library_id`` 做游标

        索引 ``idx_library_workspace_created`` 覆盖 ``(tenant, workspace,
        created_at, library_id)``：keyset 条件能走索引范围扫描。跨 workspace
        时 MySQL 仍要按 ``created_at`` 归并一下，但不会像 ``OFFSET``
        那样随页深线性变慢。

        ## 游标是不透明游标

        ``"<created_at ISO>|<library_id>"`` 是**不透明游标，前端不得解析或构造，
        只能原样回传**。软删的库（``deleted_at`` 非空）不返回：
        回收站语义对素材库不成立，库的删除是另一条路径。
        """
        limit = clamp_limit(limit)
        where, params = cursor_where("library_id", decode_cursor(cursor))
        rows = (
            await session.execute(
                text(
                    f"""
                    SELECT tenant_id, workspace_id, library_id, library_name,
                           description, status, created_at, updated_at, revision,
                           deleted_at, active_name
                      FROM asset_library
                     WHERE tenant_id = :t AND deleted_at IS NULL
                       {where}
                     ORDER BY created_at DESC, library_id DESC
                     LIMIT :lim
                    """
                ),
                {"t": tenant_id, "lim": limit + 1, **params},
            )
        ).mappings().all()
        return split_page(
            [_row_to_library(r) for r in rows],
            limit,
            id_of=lambda lib: lib.library_id,
            created_of=lambda lib: lib.created_at,
        )

    async def update_meta(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        library_id: str,
        expected_revision: int,
        fields: dict[str, object],
    ) -> None:
        """改库状态 / 说明（`AS-05` PATCH）。

        ## 为什么不能拿 ``soft_delete`` 顶替「停用」

        ``soft_delete`` 写 ``deleted_at`` 并把 ``active_name`` 置 NULL：
        那会把库里的历史素材一起送进回收站，还让同名库能立刻重建。
        `AS-05` 原文「停用与软删分开」——停用只改 ``status``，
        历史保留、可恢复、唯一键不动。

        ## 为什么用 ``fields`` 字典而不是两个可选参数

        ``description=None`` 既可能表示「不动说明」也可能表示「清空说明」。
        字典里「键不存在」= 不动，「键存在且值为 None」= 清空。

        条件带 ``deleted_at IS NULL``：已软删的库不能再改状态，
        否则回收站里的行会被悄悄改活。
        """
        if not fields:
            raise ValidationError(
                message="没有要更新的字段", reason=ReasonCode.VALIDATION_FAILED
            )
        unknown = set(fields) - _LIBRARY_PATCH_COLUMNS
        if unknown:
            raise ValidationError(
                message=f"不允许更新的列 {sorted(unknown)}",
                reason=ReasonCode.VALIDATION_FAILED,
            )
        status = fields.get("status")
        if status is not None and str(status) not in {s.value for s in LibraryStatus}:
            raise ValidationError(
                message=f"非法状态 {status}；允许 enabled/disabled",
                reason=ReasonCode.VALIDATION_FAILED,
            )

        assignments: list[str] = []
        params: dict[str, object] = {
            "t": tenant_id,
            "lid": library_id,
            "rev": expected_revision,
            "now": to_db_naive(datetime.now(UTC)),
        }
        # 列名来自上面的白名单，不是客户端输入，可以拼进 SQL
        for idx, (column, value) in enumerate(fields.items()):
            holder = f"v{idx}"
            assignments.append(f"{column} = :{holder}")
            params[holder] = value

        result = await session.execute(
            text(
                f"""
                UPDATE asset_library
                   SET {", ".join(assignments)},
                       updated_at = :now,
                       revision = revision + 1
                 WHERE tenant_id = :t AND library_id = :lid
                   AND revision = :rev AND deleted_at IS NULL
                """
            ),
            params,
        )
        if (result.rowcount or 0) != 1:
            raise ConflictError(message="素材库已被修改或不存在，请刷新后重试")


class ObjectManifestRepository:
    """对象存储清单（`26` DBT-034）。

    ``asset_asset_version.object_id`` 有外键指向本表，所以插版本前
    必须先有 manifest 记录。本仓储只实现「登记一个对象」这一最小能力
    （完整的上传/租约/清理流程属后续批次）。
    """

    async def register(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        workspace_id: str,
        library_id: str,
        bucket_alias: str,
        object_key: str,
        purpose: str,
        owner_service: str,
        size_bytes: int | None = None,
        mime: str | None = None,
        sha256: bytes | None = None,
        status: str = "active",
    ) -> str:
        """登记对象，返回 ``object_id``。

        ``key_hash`` 是 ``object_key`` 的 sha256（``BINARY(32)``），
        用于唯一性与查询而不暴露 key 本身。
        """
        oid = _new_id("obj")
        now = datetime.now(UTC)
        key_hash = hashlib.sha256(object_key.encode("utf-8")).digest()
        await session.execute(
            text(
                """
                INSERT INTO asset_object_manifest (
                    object_id, tenant_id, workspace_id, library_id,
                    bucket_alias, object_key, key_hash, size_bytes, mime,
                    object_version, purpose, status, owner_service,
                    owner_run_id, attempt_id, lease_epoch, expires_at,
                    created_at, updated_at, revision, sha256, object_etag,
                    business_node_id
                ) VALUES (
                    :oid, :t, :w, :lid,
                    :bucket, :okey, :khash, :size, :mime,
                    NULL, :purpose, :status, :svc,
                    NULL, NULL, NULL, NULL,
                    :now, :now, 1, :sha, NULL,
                    NULL
                )
                """
            ),
            {
                "oid": oid,
                "t": tenant_id,
                "w": workspace_id,
                "lid": library_id,
                "bucket": bucket_alias,
                "okey": object_key,
                "khash": key_hash,
                "size": size_bytes,
                "mime": mime,
                "purpose": purpose,
                "status": status,
                "svc": owner_service,
                "sha": sha256,
                "now": to_db_naive(now),
            },
        )
        return oid

    async def get(
        self, session: AsyncSession, *, tenant_id: str, object_id: str
    ) -> dict | None:
        """按 id 取清单（`AS-09` 完成校验、`AS-12` 登记版本、`AS-27` 签下载都要它）。

        ``sha256`` 转 hex 出去：原始值是 ``BINARY(32)``，客户端上报的
        也是 hex，两边必须同一表示才能比对。
        """
        row = (
            await session.execute(
                text(
                    """
                    SELECT object_id, tenant_id, workspace_id, library_id,
                           bucket_alias, object_key, active_location_id, size_bytes, mime,
                           object_version, purpose, status, owner_service,
                           sha256, object_etag, expires_at, created_at,
                           updated_at, revision, business_node_id
                      FROM asset_object_manifest
                     WHERE tenant_id = :t AND object_id = :oid
                     LIMIT 1
                    """
                ),
                {"t": tenant_id, "oid": object_id},
            )
        ).mappings().first()
        if not row:
            return None
        d = dict(row)
        d["sha256_hex"] = bytes(d["sha256"]).hex() if d["sha256"] is not None else None
        for k in ("expires_at", "created_at", "updated_at"):
            d[k] = ensure_utc(d[k])
        return d

    async def mark_ready(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        object_id: str,
        object_version: str | None,
        size_bytes: int,
        sha256: bytes,
        object_etag: str | None = None,
        expected_revision: int,
        location_id: str | None = None,
    ) -> None:
        """把 pending 清单转成 active（`AS-09` 完成上报）。

        ## 为什么 CAS 到 ``status='pending'``

        完成上报会重试（客户端超时重发）。第二次上报时清单已是 ``active``，
        若只按 ``revision`` 匹配，重复上报会再次改版本号。
        条件里加上 ``status = 'pending'`` 后，重复上报直接 409，
        调用方可据此判定「已经完成过了」。

        ``size_bytes`` / ``sha256`` 由**调用方比对后再传**——本方法不校验，
        因为它拿不到「客户端声称的值」，只能拿「服务端已确认的值」。
        """
        if len(sha256) != 32:
            raise ValidationError(
                message="sha256 必须是 32 字节", reason=ReasonCode.VALIDATION_FAILED
            )
        now = datetime.now(UTC)
        result = await session.execute(
            text(
                """
                UPDATE asset_object_manifest
                   SET status = 'active', active_location_id = :loc,
                       object_version = :ov,
                       object_etag = :etag,
                       size_bytes = :size,
                       sha256 = :sha,
                       updated_at = :now,
                       revision = revision + 1
                 WHERE tenant_id = :t AND object_id = :oid
                   AND revision = :rev AND status = 'pending'
                """
            ),
            {
                "t": tenant_id,
                "oid": object_id,
                "ov": object_version, "loc": location_id,
                "etag": object_etag,
                "size": size_bytes,
                "sha": sha256,
                "rev": expected_revision,
                "now": to_db_naive(now),
            },
        )
        if (result.rowcount or 0) != 1:
            raise ConflictError(message="上传清单已被修改或已完成")

        if location_id:
            changed = await session.execute(text(
                "UPDATE asset_object_location SET status='verified',verified_at=:now,updated_at=:now,"
                "object_version=:ov,object_etag=:etag,revision=revision+1 WHERE tenant_id=:t "
                "AND object_id=:oid AND location_id=:loc AND status='pending' "
                "AND size_bytes=:size AND sha256=:sha"
            ), dict(t=tenant_id, oid=object_id, loc=location_id, ov=object_version, etag=object_etag,
                    size=size_bytes, sha=sha256, now=to_db_naive(now)))
            if changed.rowcount != 1:
                raise ConflictError(message="待验证位置已变化")

    async def list_migratable_objects(
        self,
        session: AsyncSession,
        *,
        tenant_id: str = "",
        limit: int = 50,
    ) -> list[dict]:
        """M3 迁移候选：活动清单里**尚未切到目标驱动**的对象（66 §19.1/§19.2）。

        只列 ``status IN ('active','sealed')``（未删除/未被回收），按创建时间稳定排序。
        ``tenant_id`` 为空时跨租户列（运维迁移全部）；有值只列该租户。
        """
        lim = clamp_limit(limit)
        where = """AND m.status IN ('active','sealed') AND m.bucket_alias IN ('asset','artifact','public')
                   AND (m.active_location_id IS NULL OR EXISTS (
                       SELECT 1 FROM asset_object_location l
                        WHERE l.tenant_id=m.tenant_id AND l.object_id=m.object_id
                          AND l.location_id=m.active_location_id AND l.driver='minio' AND l.status='verified'
                   ))"""
        params: dict = {"lim": lim}
        if tenant_id:
            where += " AND m.tenant_id = :t"
            params["t"] = tenant_id
        rows = (
            await session.execute(
                text(
                    f"""
                    SELECT m.object_id, m.tenant_id, m.library_id, m.bucket_alias,
                           m.object_key, m.object_version, m.size_bytes, m.mime, m.active_location_id,
                           m.sha256, m.object_etag, m.status, m.revision, m.created_at
                      FROM asset_object_manifest m
                     WHERE 1 = 1 {where}
                     ORDER BY m.created_at, m.object_id
                     LIMIT :lim
                    """
                ),
                params,
            )
        ).mappings().all()
        return [dict(r) for r in rows]

    async def location(
        self, session: AsyncSession, *, manifest: dict, pending: bool = False,
    ) -> dict | None:
        """Resolve exclusively through the pinned location, never by object key alone."""
        if not manifest.get("active_location_id") and not pending:
            return None
        rows = (await session.execute(text(
            "SELECT * FROM asset_object_location WHERE tenant_id=:t AND object_id=:oid "
            "AND ((:pending=1 AND status='pending') OR (:pending=0 AND location_id=:loc)) LIMIT 2"
        ), {"t": manifest["tenant_id"], "oid": manifest["object_id"],
            "pending": int(pending), "loc": manifest.get("active_location_id")})).mappings().all()
        if not rows and pending:
            return None
        if len(rows) != 1:
            raise ConflictError(message="对象位置缺失或存在歧义")
        row = dict(rows[0])
        if (row["status"] != ("pending" if pending else "verified")
                or row["object_key"] != manifest["object_key"]
                or row["sha256"] != manifest["sha256"] or row["size_bytes"] != manifest["size_bytes"]
                or (not pending and (row["object_version"] != manifest["object_version"]
                                     or row["object_etag"] != manifest["object_etag"]))):
            raise ConflictError(message="对象位置与清单不一致")
        return row

    async def start_seal(
        self, session: AsyncSession, *, manifest: dict, run: dict, location: dict,
    ) -> None:
        now = to_db_naive(datetime.now(UTC))
        await session.execute(text("""
            INSERT INTO asset_object_transfer (
                transfer_id,tenant_id,created_at,updated_at,revision,attempt,claim_epoch,
                deadline_at,batch_id,object_id,upload_intent_id,target_location_id,kind,
                generation,expected_revision,source_snapshot,status
            ) VALUES (
                :id,:t,:now,:now,1,0,0,:deadline,:run,:oid,:oid,:loc,'seal',
                1,:rev,CAST(:snapshot AS JSON),'pending'
            )
        """), dict(id=_new_id("seal"), t=manifest["tenant_id"], now=now,
                   deadline=to_db_naive(run["deadline_at"]), run=run["run_id"],
                   oid=manifest["object_id"], loc=location["location_id"],
                   rev=manifest["revision"], snapshot=json.dumps({
                       "purpose": manifest["purpose"], "library_id": manifest["library_id"],
                       "workspace_id": manifest["workspace_id"], "sha256": manifest["sha256_hex"],
                   })))

    async def verify_seal(self, session: AsyncSession, *, manifest: dict, run_id: str, location_id: str) -> None:
        now = to_db_naive(datetime.now(UTC))
        result = await session.execute(text(
            "UPDATE asset_object_transfer SET status='verified',updated_at=:now,revision=revision+1 "
            "WHERE tenant_id=:t AND object_id=:oid AND upload_intent_id=:oid AND kind='seal' "
            "AND batch_id=:run AND target_location_id=:loc AND expected_revision=:rev "
            "AND status='pending' AND deadline_at>=:now"
        ), dict(t=manifest["tenant_id"], oid=manifest["object_id"], run=run_id, loc=location_id,
                rev=manifest["revision"], now=now))
        if result.rowcount != 1:
            raise ConflictError(message="上传验证责任已变化或已过期")

    async def consume_seal(
        self, session: AsyncSession, *, manifest: dict, version_id: str, binding_hash: bytes,
    ) -> None:
        seal = await lock_row(session, table="asset_object_transfer", scope={
            "tenant_id": manifest["tenant_id"], "upload_intent_id": manifest["object_id"],
        })
        if not seal or seal["kind"] != "seal" or seal["object_id"] != manifest["object_id"]:
            raise ConflictError(message="上传意图缺少验证记录，请先对账")
        if seal["status"] == "done":
            if seal["bound_version_id"] != version_id or seal["binding_hash"] != binding_hash:
                from sparkrise.common.contracts.errors import IdempotencyKeyReusedError

                raise IdempotencyKeyReusedError(message="原始登记参数或版本已变化")
            return
        if (seal["status"] != "verified" or not manifest["active_location_id"]
                or seal["target_location_id"] != manifest["active_location_id"]):
            raise ConflictError(message="上传意图未完成原位置验证")
        await self.location(session, manifest=manifest)
        now = to_db_naive(datetime.now(UTC))
        changed = await session.execute(text(
            "UPDATE asset_object_transfer SET bound_version_id=:vid,binding_hash=:digest,status='done',"
            "completed_at=:now,updated_at=:now,revision=revision+1 WHERE tenant_id=:t "
            "AND transfer_id=:id AND revision=:rev AND status='verified' AND bound_version_id IS NULL"
        ), dict(vid=version_id, digest=binding_hash, now=now, t=manifest["tenant_id"],
                id=seal["transfer_id"], rev=seal["revision"]))
        if changed.rowcount != 1:
            raise ConflictError(message="意图已被消费")

    async def stage_location(
        self, session: AsyncSession, *, tenant_id: str, object_id: str,
        driver: str, region: str, bucket: str, key: str, digest: bytes, size: int,
    ) -> None:
        import hashlib

        await session.execute(text("""
            INSERT INTO asset_object_location
              (location_id,tenant_id,created_at,updated_at,revision,object_id,driver,
               storage_config_id,region,bucket,object_key,key_hash,size_bytes,sha256,status)
            VALUES (:loc,:t,:now,:now,1,:oid,:driver,:cfg,:region,:bucket,:key,:kh,:size,:sha,'pending')
        """), dict(loc=_new_id("loc"), t=tenant_id, oid=object_id, now=to_db_naive(datetime.now(UTC)),
                   driver=driver, cfg=hashlib.sha256(f"{driver}:{region}:{bucket}".encode()).hexdigest(),
                   region=region, bucket=bucket, key=key, kh=hashlib.sha256(key.encode()).digest(),
                   size=size, sha=digest))

    async def switch_object_driver(
        self, session: AsyncSession, *, tenant_id: str, object_id: str,
        expected_revision: int, object_etag: str | None, size_bytes: int,
        bucket: str, region: str, key: str, digest: bytes, version: str | None,
        source_location_id: str | None = None,
    ) -> None:
        """Keep the logical bucket stable. The verified location and pointer commit together."""
        import hashlib
        import uuid

        params = {
            "loc": uuid.uuid4().hex, "t": tenant_id, "oid": object_id,
            "now": to_db_naive(datetime.now(UTC)), "rev": expected_revision,
            "bucket": bucket, "region": region, "key": key, "src": source_location_id,
            "cfg": hashlib.sha256(f"oss:{region}:{bucket}".encode()).hexdigest(),
            "kh": hashlib.sha256(key.encode()).digest(), "sha": digest,
            "etag": object_etag, "size": size_bytes, "version": version,
        }
        result = await session.execute(text("""
            UPDATE asset_object_manifest SET active_location_id=:loc,
                   object_version=:version, object_etag=:etag, size_bytes=:size,
                   updated_at=:now, revision=revision+1
             WHERE tenant_id=:t AND object_id=:oid AND revision=:rev
               AND status IN ('active','sealed')
               AND ((:src IS NULL AND active_location_id IS NULL) OR active_location_id=:src)
               AND object_key=:key AND sha256=:sha
        """), params)
        if result.rowcount != 1:
            raise ConflictError(message="对象已变化或已有活动位置")
        await session.execute(text("""
            INSERT INTO asset_object_location
              (location_id,tenant_id,created_at,updated_at,revision,object_id,driver,
               storage_config_id,region,bucket,object_key,key_hash,object_version,
               object_etag,size_bytes,sha256,verified_at,status)
            VALUES (:loc,:t,:now,:now,1,:oid,'oss',:cfg,:region,:bucket,:key,:kh,
                    :version,:etag,:size,:sha,:now,'verified')
        """), params)

    async def mark_object_deleted(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        object_id: str,
        expected_revision: int,
    ) -> None:
        """GC 物理删除对象后，把清单从 ``deleting`` 推进到 ``deleted``（66 §17.3）。

        CAS 条件含 ``status = 'deleting'`` 与 ``revision``：重复执行 / 并发只生效一次。
        """
        now = datetime.now(UTC)
        result = await session.execute(
            text(
                """
                UPDATE asset_object_manifest
                   SET status = 'deleted', updated_at = :now,
                       revision = revision + 1
                 WHERE tenant_id = :t AND object_id = :oid
                   AND revision = :rev AND status = 'deleting'
                """
            ),
            {
                "t": tenant_id,
                "oid": object_id,
                "rev": expected_revision,
                "now": to_db_naive(now),
            },
        )
        if (result.rowcount or 0) != 1:
            raise ConflictError(message="对象清单状态已变化，GC 未生效")

    async def list_gc_eligible_objects(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        limit: int = 200,
    ) -> list[dict]:
        """GC 二次复核：只返回可以物理清理的对象清单行（不负责真删对象）。

        ## 为什么不能只按 ``status='deleting'`` 直接删

        ``deleting`` 是 `AS-13` purge / 清空回收站留下的**清理意图**。对象
        被标 ``deleting`` 之后，素材仍可能被恢复（例如旧数据/并发窗口遗留的
        半成品状态），这时对象还是活素材的唯一副本。GC 若只认 manifest
        状态就会把活素材的文件删掉——不可逆。所以真正删对象前必须同时满足：

        1. manifest ``status='deleting'``；
        2. 同一素材主档 ``status='deleting'`` 且 ``deleted_at IS NOT NULL``
           （确实处在清理意图里，不是被恢复成 ``ready`` 的活素材）；
        3. **没有**指向该素材的 ``asset_asset_reference.status='active'`` 引用。

        ## 异常必须停机，不静默跳过

        若库里存在「活跃主档（``deleted_at IS NULL`` 或 ``status <> 'deleting'``）
        仍挂着 ``deleting`` 对象」的行，说明主档与对象状态已经不一致（恢复
        路径/旧版本缺陷遗留）。这时**不能**返回「剩下那些看起来没问题的」
        让 GC 继续删——异常行可能正是某个活素材的唯一对象副本，还可能伴随
        备份/恢复窗口未核对。直接抛 ``ConflictError`` 让 GC 停机交运维核对；
        ``find_active_assets_with_deleting_objects`` 用于告警/定位。
        """
        anomalies = await self.find_active_assets_with_deleting_objects(
            session, tenant_id=tenant_id, limit=1
        )
        if anomalies:
            raise ConflictError(
                message=(
                    "检测到活跃素材仍挂有待清理对象，GC 已暂停，请运维核对存储与备份"
                )
            )
        lim = clamp_limit(limit)
        rows = (
            await session.execute(
                text(
                    """
                    SELECT m.object_id, m.tenant_id, m.library_id, m.object_key,
                           m.object_version, m.status, m.revision, m.created_at,
                           m.bucket_alias, m.active_location_id, m.sha256, m.object_etag, m.size_bytes
                      FROM asset_object_manifest m
                     WHERE m.tenant_id = :t
                       AND m.status = 'deleting'
                       AND EXISTS (
                            SELECT 1
                              FROM asset_asset_version v
                              JOIN asset_asset a
                                ON a.tenant_id = v.tenant_id
                               AND a.asset_id = v.asset_id
                             WHERE v.tenant_id = m.tenant_id
                               AND v.object_id = m.object_id
                               AND a.status = 'deleting'
                               AND a.deleted_at IS NOT NULL
                       )
                       AND NOT EXISTS (
                            SELECT 1
                              FROM asset_asset_reference r
                             WHERE r.tenant_id = m.tenant_id
                               AND r.resource_type = 'asset'
                               AND r.status = 'active'
                               AND r.resource_id IN (
                                    SELECT v2.asset_id
                                      FROM asset_asset_version v2
                                     WHERE v2.tenant_id = m.tenant_id
                                       AND v2.object_id = m.object_id
                               )
                       )
                     ORDER BY m.created_at, m.object_id
                     LIMIT :lim
                    """
                ),
                {"t": tenant_id, "lim": lim},
            )
        ).mappings().all()
        return [dict(r) for r in rows]

    async def find_active_assets_with_deleting_objects(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        limit: int = 50,
    ) -> list[dict]:
        """异常检测：主档不是「已删+清理中」却挂着 ``deleting`` 对象的素材。

        正常路径下 purge 把主档与对象清单同事务一起置 ``deleting``；
        命中说明主档被恢复（或旧数据只标了对象/只标了主档），需要运维先
        核对再继续 GC。只返回安全列（不含对象键正文/签名）。
        """
        lim = clamp_limit(limit)
        rows = (
            await session.execute(
                text(
                    """
                    SELECT DISTINCT a.asset_id, a.library_id, a.status,
                           a.deleted_at, a.revision, m.object_id
                      FROM asset_object_manifest m
                      JOIN asset_asset_version v
                        ON v.tenant_id = m.tenant_id
                       AND v.object_id = m.object_id
                      JOIN asset_asset a
                        ON a.tenant_id = v.tenant_id
                       AND a.asset_id = v.asset_id
                     WHERE m.tenant_id = :t
                       AND m.status = 'deleting'
                       AND (a.deleted_at IS NULL OR a.status <> 'deleting')
                     ORDER BY a.asset_id, m.object_id
                     LIMIT :lim
                    """
                ),
                {"t": tenant_id, "lim": lim},
            )
        ).mappings().all()
        return [dict(r) for r in rows]


#: 节点的 ``profile_kind`` 由「哪张档案表里有这行」决定，不存冗余列。
#: 调用方把节点表别名成 ``n``；三个 EXISTS 都走各自 ``(tenant, library, 主键)`` 索引。
_PROFILE_KIND_SQL = """
    CASE
      WHEN EXISTS (SELECT 1 FROM asset_brand_profile bp
                    WHERE bp.tenant_id = n.tenant_id
                      AND bp.library_id = n.library_id
                      AND bp.brand_id = n.node_id
                      AND bp.deleted_at IS NULL) THEN 'brand'
      WHEN EXISTS (SELECT 1 FROM asset_company_profile cp
                    WHERE cp.tenant_id = n.tenant_id
                      AND cp.library_id = n.library_id
                      AND cp.node_id = n.node_id) THEN 'company'
      WHEN EXISTS (SELECT 1 FROM asset_product_profile pp
                    WHERE pp.tenant_id = n.tenant_id
                      AND pp.library_id = n.library_id
                      AND pp.node_id = n.node_id) THEN 'product'
      ELSE NULL
    END AS profile_kind
"""


#: 节点**子树内**未删除素材条数（`AS-32`/`AS-33` 的 ``asset_count``）。
#:
#: 口径与 `AS-11` 的 ``business_node_id`` 过滤**严格一致**：该节点 + 整棵子树，
#: 只算 ``deleted_at IS NULL`` 的素材，**含自身**。调用方把节点表别名成 ``n``。
#:
#: 两支相加而不是 UNION 进一个派生表：派生表里引用不到外层 ``n``（MySQL 要
#: ``LATERAL``），而这两支的集合天然不相交——第一支只数直接挂在节点自身的，
#: 第二支只数 ``depth > 0`` 的后代——相加就是并集，不必去重。
#:
#: 第一支不是冗余：闭包表是派生数据，历史节点可能缺 ``(X,X,0)`` 自引用行，
#: 那时第二支查不到自身，只有这一支能把「自己身上的素材」算进来。契约写明
#: 「含自身」，所以不能省。
_ASSET_COUNT_SQL = """
    (
      (SELECT COUNT(*) FROM asset_asset a
        WHERE a.tenant_id = n.tenant_id
          AND a.library_id = n.library_id
          AND a.business_node_id = n.node_id
          AND a.deleted_at IS NULL)
      +
      (SELECT COUNT(*) FROM asset_business_node_closure c
         JOIN asset_asset a
           ON a.tenant_id = c.tenant_id
          AND a.library_id = c.library_id
          AND a.business_node_id = c.descendant_node_id
          AND a.deleted_at IS NULL
        WHERE c.tenant_id = n.tenant_id
          AND c.library_id = n.library_id
          AND c.ancestor_node_id = n.node_id
          AND c.depth > 0)
    ) AS asset_count
"""


class BusinessNodeRepository:
    """业务节点（`26` DBT-079）。

    ``asset_asset.business_node_id`` 有**复合外键**指向
    ``(tenant_id, library_id, node_id)``，所以素材必须先有节点。

    本仓储只实现「建根节点」这一最小能力——完整的树操作
    （移动/合并/闭包表维护）属后续批次。
    """

    async def create(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        workspace_id: str,
        library_id: str,
        node_type_code: str,
        display_name: str | None = None,
        parent_node_id: str | None = None,
    ) -> str:
        """建节点，返回 ``node_id``。"""
        nid = _new_id("nod")
        now = datetime.now(UTC)
        await session.execute(
            text(
                """
                INSERT INTO asset_business_node (
                    tenant_id, workspace_id, library_id, node_id, parent_node_id,
                    node_type_code, display_name, sibling_key,
                    attributes, status, sort_order, deleted_at,
                    created_at, updated_at, revision
                ) VALUES (
                    :t, :w, :lid, :nid, :parent,
                    :ntype, :dname, NULL,
                    CAST('{}' AS JSON), 'active', 0, NULL,
                    :now, :now, 1
                )
                """
            ),
            {
                "t": tenant_id,
                "w": workspace_id,
                "lid": library_id,
                "nid": nid,
                "parent": parent_node_id,
                "ntype": node_type_code,
                "dname": display_name,
                "now": to_db_naive(now),
            },
        )
        return nid

    async def root_node_id(
        self, session: AsyncSession, *, tenant_id: str, library_id: str
    ) -> str | None:
        """本库的**根节点** ID（``library_root``，每库一根）。

        `AS-28` / `PL-08` 的导出记录有复合外键指向
        ``asset_business_node(tenant_id, library_id, node_id)``，而 plan 侧的
        ``business_node_id`` 只是库级逻辑引用（不保证是真实 ``node_id``）。
        所以「这个库的节点根在哪」必须由 asset 域回答，而不是让调用方猜一个
        ID 去撞外键。

        取 ``parent_node_id IS NULL`` 的 ``library_root``：``21`` §13.2 规定
        根类型永久保留、每库一根，故不需要 ``ORDER BY`` 去排序多个候选。
        """
        row = (
            await session.execute(
                text(
                    """
                    SELECT node_id
                      FROM asset_business_node
                     WHERE tenant_id = :t AND library_id = :lib
                       AND node_type_code = 'library_root'
                       AND parent_node_id IS NULL
                       AND deleted_at IS NULL
                     LIMIT 1
                    """
                ),
                {"t": tenant_id, "lib": library_id},
            )
        ).mappings().first()
        return None if row is None else str(row["node_id"])

    async def get(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        library_id: str,
        node_id: str,
    ) -> dict | None:
        """读单个节点（`AS-33` GET）。

        ``profile_kind`` 用三个 EXISTS 现算（见 ``_PROFILE_KIND_SQL``）——
        节点表没有这一列，凭 ``node_type_code`` 猜会把 company/product
        猜成同一个值。

        ``deleted_at`` 非空仍返回：详情要能回答「这个节点被删了」，
        由路由决定 404，而不是让仓储把「不存在」和「已删」混成一个答案。

        **这里不算 ``asset_count``**：``get`` 还被 AS-16 受理（只验节点存在）
        和 `AS-02` 品牌详情用，让它们为一次聚合付费是白花；`AS-33` 自己调
        ``asset_count``。
        """
        row = (
            await session.execute(
                text(
                    f"""
                    SELECT n.node_id, n.library_id, n.parent_node_id,
                           n.node_type_code, n.display_name, n.sort_order,
                           n.attributes, n.status, n.deleted_at,
                           n.created_at, n.updated_at, n.revision,
                           {_PROFILE_KIND_SQL}
                      FROM asset_business_node n
                     WHERE n.tenant_id = :t AND n.library_id = :lib
                       AND n.node_id = :nid
                     LIMIT 1
                    """
                ),
                {"t": tenant_id, "lib": library_id, "nid": node_id},
            )
        ).mappings().first()
        return _node_row(row) if row else None

    async def asset_count(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        library_id: str,
        node_id: str,
    ) -> int:
        """该节点**子树内**未删除素材条数（`AS-33` 详情 / `AS-33` PATCH 用）。

        与 ``list_by_parent`` 的 ``asset_count`` 列**同一份 SQL**
        （``_ASSET_COUNT_SQL``）：两处各写一遍迟早漂移成「列表 12 条、
        点进去 0 条」，那正是本字段要消灭的问题。
        """
        return int(
            (
                await session.execute(
                    text(
                        f"""
                        SELECT {_ASSET_COUNT_SQL}
                          FROM asset_business_node n
                         WHERE n.tenant_id = :t AND n.library_id = :lib
                           AND n.node_id = :nid
                        """
                    ),
                    {"t": tenant_id, "lib": library_id, "nid": node_id},
                )
            ).scalar()
            or 0
        )

    async def list_by_parent(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        library_id: str,
        parent_node_id: str | None = None,
        cursor: str | None = None,
        limit: int = 50,
    ) -> tuple[list[dict], str | None]:
        """列某父节点下的直接子节点（`AS-32`）。

        ``parent_node_id`` 为空 = 列全库节点：树控件要能一次拿到「本库有哪些
        类型的节点」，只给子节点列表会让它必须逐层点开才发现有的类型。

        **不返回已软删节点**：删掉的节点还出现在树里，用户点了会得到 404。

        ## 游标

        ``"<created_at ISO>|<node_id>"`` 是**不透明游标，前端不得解析或构造，
        只能原样回传**。排序按 ``created_at DESC``（`31` §1 默认），
        展示顺序由 ``sort_order`` 表达，前端在本页内自行排。

        ``asset_count`` 用 ``_ASSET_COUNT_SQL`` 现算（不是表列）：节点表存一份
        计数就要在每个素材增删/软删/恢复/移动处同步，迟早对不上；查询期算
        只多一次索引 range scan。
        """
        limit = clamp_limit(limit)
        where, params = cursor_where("node_id", decode_cursor(cursor))
        parent_filter = ""
        if parent_node_id is not None:
            parent_filter = "AND n.parent_node_id = :pid"
            params["pid"] = parent_node_id
        rows = (
            await session.execute(
                text(
                    f"""
                    SELECT n.node_id, n.library_id, n.parent_node_id,
                           n.node_type_code, n.display_name, n.sort_order,
                           n.attributes, n.status, n.deleted_at,
                           n.created_at, n.updated_at, n.revision,
                           {_ASSET_COUNT_SQL},
                           {_PROFILE_KIND_SQL}
                      FROM asset_business_node n
                     WHERE n.tenant_id = :t AND n.library_id = :lib
                       AND n.deleted_at IS NULL
                       {parent_filter}
                       {where}
                     ORDER BY n.created_at DESC, n.node_id DESC
                     LIMIT :lim
                    """
                ),
                {"t": tenant_id, "lib": library_id, "lim": limit + 1, **params},
            )
        ).mappings().all()
        return split_page(
            [_node_row(r) for r in rows],
            limit,
            id_of=lambda n: str(n["node_id"]),
            created_of=lambda n: n["created_at"],
        )

    async def update_meta(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        library_id: str,
        node_id: str,
        display_name: str | None = None,
        sort_order: int | None = None,
        expected_revision: int,
    ) -> None:
        """只改展示字段（`AS-33` PATCH）。

        ## 为什么这里没有 ``parent_node_id`` / ``node_type_code``

        改父级或改类型是**结构变更**：要重建闭包边、算影响集、过权限交集。
        裸改这两列等于绕过 `AS-34` 的影响集预检。签名里干脆不出现这两个参数，
        调用方连「顺手传一个」的机会都没有。

        ## ``sibling_key`` 跟着改名走

        ``uk (tenant, library, parent_node_id, sibling_key)`` 是同父重名的唯一防线。
        改名不更新 ``sibling_key`` 的话，同一父下两个节点可以显示成同一个名字。
        根节点（``parent_node_id`` 为空）按 DDL 约定保持 ``sibling_key = NULL``。

        ``sort_order`` / ``display_name`` 传 ``None`` 表示「不动这一列」，
        用 ``CASE`` 而不是 ``COALESCE`` 是因为 ``sort_order = 0`` 是合法值。
        """
        now = datetime.now(UTC)
        sibling_key = normalize_name(display_name) if display_name is not None else None

        if display_name is not None:
            # 同父重名预检：唯一键最终会拒，但先查一次能给出可读的 409
            dup = (
                await session.execute(
                    text(
                        """
                        SELECT 1 FROM asset_business_node
                         WHERE tenant_id = :t AND library_id = :lib
                           AND parent_node_id <=> (
                               SELECT parent_node_id FROM asset_business_node
                                WHERE tenant_id = :t AND library_id = :lib
                                  AND node_id = :nid)
                           AND sibling_key = :skey AND node_id <> :nid
                         LIMIT 1
                        """
                    ),
                    {
                        "t": tenant_id,
                        "lib": library_id,
                        "nid": node_id,
                        "skey": sibling_key,
                    },
                )
            ).first()
            if dup:
                raise ConflictError(message="同一父节点下已有同名节点")

        result = await session.execute(
            text(
                """
                UPDATE asset_business_node
                   SET display_name = CASE WHEN :dname IS NULL THEN display_name
                                           ELSE :dname END,
                       sibling_key = CASE WHEN :dname IS NULL THEN sibling_key
                                          WHEN parent_node_id IS NULL THEN NULL
                                          ELSE :skey END,
                       sort_order = CASE WHEN :sort IS NULL THEN sort_order
                                         ELSE :sort END,
                       updated_at = :now,
                       revision = revision + 1
                 WHERE tenant_id = :t AND library_id = :lib AND node_id = :nid
                   AND revision = :rev AND deleted_at IS NULL
                """
            ),
            {
                "t": tenant_id,
                "lib": library_id,
                "nid": node_id,
                "dname": display_name,
                "skey": sibling_key,
                "sort": sort_order,
                "rev": expected_revision,
                "now": to_db_naive(now),
            },
        )
        if (result.rowcount or 0) != 1:
            raise ConflictError(message="节点已被修改或不存在，请刷新后重试")


class AssetRepository:
    """素材读写。"""

    async def create(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        workspace_id: str,
        library_id: str,
        asset_type: str,
        file_key: str,
        sha256: bytes,
        uploader: str,
        business_node_id: str,
        size_bytes: int = 0,
        category_id: str | None = None,
        rights_status: RightsStatus = RightsStatus.PENDING,
    ) -> Asset:
        """创建素材主档（**``current_version_id`` 为 NULL**，`26` §2.3）。"""
        if len(sha256) != 32:
            raise ValidationError(
                message="sha256 必须是 32 字节（BINARY(32)）",
                reason=ReasonCode.VALIDATION_FAILED,
            )
        aid = _new_id("ast")
        now = datetime.now(UTC)
        await session.execute(
            text(
                """
                INSERT INTO asset_asset (
                    tenant_id, workspace_id, asset_id, library_id, category_id,
                    asset_type, file_key, sha256, size_bytes, duration_sec,
                    tags, ai_tags, status, version, uploader, license,
                    auth_expire, channels, commercial, angles_3d, project_tags,
                    degraded, error_code, deleted_at, created_at, updated_at,
                    revision, current_version_id, rights_status, business_node_id
                ) VALUES (
                    :t, :w, :aid, :lid, :cat,
                    :atype, :fkey, :sha, :size, 0,
                    CAST('[]' AS JSON), CAST('[]' AS JSON), :status, 1, :up, NULL,
                    NULL, CAST('[]' AS JSON), 1, CAST('[]' AS JSON), CAST('[]' AS JSON),
                    0, NULL, NULL, :now, :now,
                    1, NULL, :rights, :node
                )
                """
            ),
            {
                "t": tenant_id,
                "w": workspace_id,
                "aid": aid,
                "lid": library_id,
                "cat": category_id,
                "atype": asset_type,
                "fkey": file_key,
                "sha": sha256,
                "size": size_bytes,
                "status": AssetStatus.PENDING.value,
                "up": uploader,
                "rights": rights_status.value,
                "node": business_node_id,
                "now": to_db_naive(now),
            },
        )
        log.info("素材主档已创建", extra=log_extra(event_name="asset.asset.created"))
        return Asset(
            tenant_id=tenant_id,
            workspace_id=workspace_id,
            asset_id=aid,
            library_id=library_id,
            asset_type=asset_type,
            file_key=file_key,
            sha256=sha256,
            size_bytes=size_bytes,
            status=AssetStatus.PENDING,
            version=1,
            uploader=uploader,
            rights_status=rights_status,
            business_node_id=business_node_id,
            created_at=now,
            updated_at=now,
            revision=1,
            category_id=category_id,
            current_version_id=None,
        )

    async def get(
        self, session: AsyncSession, *, tenant_id: str, asset_id: str
    ) -> Asset | None:
        row = (
            await session.execute(
                text(
                    """
                    SELECT tenant_id, workspace_id, asset_id, library_id, category_id,
                           asset_type, file_key, sha256, size_bytes, duration_sec,
                           tags, ai_tags, status, version, uploader, license,
                           auth_expire, channels, commercial, angles_3d, project_tags,
                           degraded, error_code, deleted_at, created_at, updated_at,
                           revision, current_version_id, rights_status, business_node_id
                      FROM asset_asset
                     WHERE tenant_id = :t AND asset_id = :aid
                     LIMIT 1
                    """
                ),
                {"t": tenant_id, "aid": asset_id},
            )
        ).mappings().first()
        return _row_to_asset(row) if row else None

    async def list_by_library(
        self, session: AsyncSession, *, tenant_id: str, library_id: str, limit: int = 50
    ) -> list[Asset]:
        """列某库的有效素材（不含软删）。``limit`` 由调用方按预算传入。"""
        rows = (
            await session.execute(
                text(
                    """
                    SELECT tenant_id, workspace_id, asset_id, library_id, category_id,
                           asset_type, file_key, sha256, size_bytes, duration_sec,
                           tags, ai_tags, status, version, uploader, license,
                           auth_expire, channels, commercial, angles_3d, project_tags,
                           degraded, error_code, deleted_at, created_at, updated_at,
                           revision, current_version_id, rights_status, business_node_id
                      FROM asset_asset
                     WHERE tenant_id = :t AND library_id = :lid AND deleted_at IS NULL
                     ORDER BY created_at DESC
                     LIMIT :lim
                    """
                ),
                {"t": tenant_id, "lid": library_id, "lim": limit},
            )
        ).mappings().all()
        return [_row_to_asset(r) for r in rows]

    async def list_deleted(
        self, session: AsyncSession, *, tenant_id: str, library_id: str, limit: int = 50
    ) -> list[Asset]:
        """列回收站（``AS-14``）。与 ``list_by_library`` 只差 ``deleted_at`` 方向。

        **单独一个方法而不是给 ``list_by_library`` 加参数**：
        回收站与正常列表是两条权限路径（前者要恢复/物理清理权限），
        共用一个方法会让「忘记传参数就列出已删素材」变成默认行为。
        """
        rows = (
            await session.execute(
                text(
                    """
                    SELECT tenant_id, workspace_id, asset_id, library_id, category_id,
                           asset_type, file_key, sha256, size_bytes, duration_sec,
                           tags, ai_tags, status, version, uploader, license,
                           auth_expire, channels, commercial, angles_3d, project_tags,
                           degraded, error_code, deleted_at, created_at, updated_at,
                           revision, current_version_id, rights_status, business_node_id
                      FROM asset_asset
                     WHERE tenant_id = :t AND library_id = :lid
                       AND deleted_at IS NOT NULL
                     ORDER BY deleted_at DESC
                     LIMIT :lim
                    """
                ),
                {"t": tenant_id, "lid": library_id, "lim": limit},
            )
        ).mappings().all()
        return [_row_to_asset(r) for r in rows]

    async def list_by_library_page(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        library_id: str,
        cursor: str | None = None,
        limit: int = 50,
    ) -> tuple[list[Asset], str | None]:
        """列某库的有效素材（`AS-11`），带 keyset 游标。

        **与 ``list_by_library`` 并存而不是改它**：后者被详情/校验等内部
        调用当作「取最近 N 条」，改成返回元组会波及一批调用点。

        排序键必须是 ``created_at DESC, asset_id DESC``：游标编码的就是
        ``created_at`` + 主键，排序键与游标键不一致会静默漏行或重复行。

        游标是**不透明游标，前端不得解析或构造，只能原样回传**——
        自己拼游标会在服务端换排序键时静默错页。
        """
        limit = clamp_limit(limit)
        where, params = cursor_where("asset_id", decode_cursor(cursor))
        rows = (
            await session.execute(
                text(
                    f"""
                    SELECT tenant_id, workspace_id, asset_id, library_id, category_id,
                           asset_type, file_key, sha256, size_bytes, duration_sec,
                           tags, ai_tags, status, version, uploader, license,
                           auth_expire, channels, commercial, angles_3d, project_tags,
                           degraded, error_code, deleted_at, created_at, updated_at,
                           revision, current_version_id, rights_status, business_node_id
                      FROM asset_asset
                     WHERE tenant_id = :t AND library_id = :lid AND deleted_at IS NULL
                       {where}
                     ORDER BY created_at DESC, asset_id DESC
                     LIMIT :lim
                    """
                ),
                {"t": tenant_id, "lid": library_id, "lim": limit + 1, **params},
            )
        ).mappings().all()
        return split_page(
            [_row_to_asset(r) for r in rows],
            limit,
            id_of=lambda a: a.asset_id,
            created_of=lambda a: a.created_at,
        )

    async def list_deleted_page(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        library_id: str,
        cursor: str | None = None,
        limit: int = 50,
    ) -> tuple[list[Asset], str | None]:
        """列回收站（`AS-14`），带 keyset 游标。

        与 ``list_deleted`` 只差「多取一行 + 返回 ``next_cursor``」。

        这里按 ``created_at`` 而不是 ``deleted_at`` 排序：游标键是
        ``created_at`` + 主键，两者必须一致，否则翻页会漏行。
        回收站规模远小于全表，按创建时间回溯同样可用。

        游标是**不透明游标，前端不得解析或构造，只能原样回传**。
        """
        limit = clamp_limit(limit)
        where, params = cursor_where("asset_id", decode_cursor(cursor))
        rows = (
            await session.execute(
                text(
                    f"""
                    SELECT tenant_id, workspace_id, asset_id, library_id, category_id,
                           asset_type, file_key, sha256, size_bytes, duration_sec,
                           tags, ai_tags, status, version, uploader, license,
                           auth_expire, channels, commercial, angles_3d, project_tags,
                           degraded, error_code, deleted_at, created_at, updated_at,
                           revision, current_version_id, rights_status, business_node_id
                      FROM asset_asset
                     WHERE tenant_id = :t AND library_id = :lid
                       AND deleted_at IS NOT NULL
                       {where}
                     ORDER BY created_at DESC, asset_id DESC
                     LIMIT :lim
                    """
                ),
                {"t": tenant_id, "lid": library_id, "lim": limit + 1, **params},
            )
        ).mappings().all()
        return split_page(
            [_row_to_asset(r) for r in rows],
            limit,
            id_of=lambda a: a.asset_id,
            created_of=lambda a: a.created_at,
        )

    async def list_by_library_filtered_page(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        library_id: str,
        cursor: str | None = None,
        limit: int = 50,
        asset_type: str | None = None,
        status: str | None = None,
        tag: str | None = None,
        category_id: str | None = None,
        business_node_ids: list[str] | None = None,
        deleted_only: bool = False,
        exclude_cleaning: bool = False,
    ) -> tuple[list[Asset], str | None]:
        """列某库素材（`AS-11` / `AS-14`），**过滤在 SQL 里做**，带 keyset 游标。

        ## 为什么不能「先取一页再在内存里过滤」

        内存里 ``[a for a in items if ...]`` 会让某一页恰好全被滤掉时
        返回「空数组 + 非空 ``next_cursor``」：前端看到空数组就判「没有数据」
        并停止翻页，**后面仍然匹配的行永远看不到**——这是静默丢数据，
        比报错严重得多（没有任何信号）。而且每页实际条数时多时少，
        前端连「是否到底」都无法判断。过滤条件必须进 ``WHERE``。

        ## 过滤条件

        ``tag`` 打在 ``tags``（JSON 数组）上，用
        ``JSON_CONTAINS(tags, JSON_QUOTE(:tag))``——MySQL 的 JSON 数组
        用 ``LIKE '%tag%'`` 会把 ``cat`` 误命中 ``category``。

        ``business_node_ids`` 是**子树展开后的节点集合**（由调用方用闭包表
        算好），``None`` 或空列表表示不按节点过滤。

        ``deleted_only`` 切换 ``deleted_at IS NOT NULL``（回收站）与
        ``IS NULL``（有效素材）——两者共用一段 SQL，避免两份几乎一样的
        语句各自漂移出「一个有过滤、一个没有」的毛病。

        ``exclude_cleaning`` 再排掉 ``status='deleting'`` 的行（已下清理指令、
        对象清单已进 GC 队列，不可恢复）。**默认 False**：回收站视图
        （`AS-14`）与清空回收站的翻页传 True，其它调用方不受影响——
        这个参数表达的是「回收站要不要列已清理的行」，不是通用状态过滤。
        清空回收站的翻页也传 True，好处是重放（游标重试/用户点两次）时
        已处理的素材不再被算进 ``processed``，翻页读集也不会被自己刚改的
        状态扰动。

        ## 游标

        ``"<created_at ISO>|<asset_id>"`` 是**不透明游标，前端不得解析或构造，
        只能原样回传**。排序键与游标键都是 ``created_at DESC, asset_id DESC``。
        """
        limit = clamp_limit(limit)
        where, cursor_params = cursor_where("asset_id", decode_cursor(cursor))
        filters = [
            "tenant_id = :t",
            "library_id = :lib",
            "deleted_at IS NOT NULL" if deleted_only else "deleted_at IS NULL",
        ]
        if exclude_cleaning:
            filters.append("status <> :cleaning")
            params_extra: dict[str, object] = {"cleaning": AssetStatus.DELETING.value}
        else:
            params_extra = {}
        params: dict[str, object] = {
            "t": tenant_id,
            "lib": library_id,
            "lim": limit + 1,
            **params_extra,
        }
        if asset_type is not None:
            filters.append("asset_type = :atype")
            params["atype"] = asset_type
        if status is not None:
            filters.append("status = :st")
            params["st"] = status
        if tag is not None:
            filters.append("JSON_CONTAINS(tags, JSON_QUOTE(:tag))")
            params["tag"] = tag
        if category_id is not None:
            filters.append("category_id = :cat")
            params["cat"] = category_id
        if business_node_ids:
            keys = [f"node{i}" for i in range(len(business_node_ids))]
            filters.append(
                "business_node_id IN (" + ", ".join(f":{k}" for k in keys) + ")"
            )
            params.update(dict(zip(keys, business_node_ids, strict=True)))

        filter_sql = " AND ".join(filters)
        rows = (
            await session.execute(
                text(
                    f"""
                    SELECT tenant_id, workspace_id, asset_id, library_id, category_id,
                           asset_type, file_key, sha256, size_bytes, duration_sec,
                           tags, ai_tags, status, version, uploader, license,
                           auth_expire, channels, commercial, angles_3d, project_tags,
                           degraded, error_code, deleted_at, created_at, updated_at,
                           revision, current_version_id, rights_status, business_node_id
                      FROM asset_asset
                     WHERE {filter_sql}
                       {where}
                     ORDER BY created_at DESC, asset_id DESC
                     LIMIT :lim
                    """
                ),
                {**params, **cursor_params},
            )
        ).mappings().all()
        return split_page(
            [_row_to_asset(r) for r in rows],
            limit,
            id_of=lambda a: a.asset_id,
            created_of=lambda a: a.created_at,
        )

    async def set_current_version(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        asset_id: str,
        version_id: str,
        expected_revision: int,
    ) -> None:
        """回填 ``current_version_id``（`26` §2.3 第三步）。"""
        now = datetime.now(UTC)
        result = await session.execute(
            text(
                """
                UPDATE asset_asset
                   SET current_version_id = :vid,
                       updated_at = :now,
                       revision = revision + 1
                 WHERE tenant_id = :t AND asset_id = :aid AND revision = :rev
                """
            ),
            {
                "t": tenant_id,
                "aid": asset_id,
                "vid": version_id,
                "rev": expected_revision,
                "now": to_db_naive(now),
            },
        )
        if (result.rowcount or 0) != 1:
            raise ConflictError(message="素材已被修改，请刷新后重试")

    async def apply_parse_outcome(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        asset_id: str,
        version_id: str,
        status: str,
        error_code: str | None = None,
    ) -> bool:
        """解析终态回写素材主档（``asset.parse`` → ``asset_asset.status``）。

        **只写「当前版本＝本次解析版本」的未删素材**：旧版本的解析结果晚到时，
        素材可能已经切到新版本，不能拿旧版本的成败改写新版本的状态。
        已是目标 ``(status, error_code)`` 时不改行——重复投递不涨 ``revision``，
        避免无意义地撞其他写路径的乐观锁。
        """
        if status not in (AssetStatus.READY.value, AssetStatus.FAILED.value):
            raise ValidationError(
                message="解析终态只能是 ready / failed",
                reason=ReasonCode.VALIDATION_FAILED,
            )
        now = datetime.now(UTC)
        result = await session.execute(
            text(
                """
                UPDATE asset_asset
                   SET status = :st, error_code = :ec, updated_at = :now,
                       revision = revision + 1
                 WHERE tenant_id = :t AND asset_id = :aid
                   AND current_version_id = :vid
                   AND deleted_at IS NULL
                   AND status NOT IN (:deleted, :deleting)
                   AND (status <> :st OR COALESCE(error_code, '') <> COALESCE(:ec, ''))
                """
            ),
            {
                "t": tenant_id,
                "aid": asset_id,
                "vid": version_id,
                "st": status,
                "ec": error_code or None,
                "deleted": AssetStatus.DELETED.value,
                "deleting": AssetStatus.DELETING.value,
                "now": to_db_naive(now),
            },
        )
        return (result.rowcount or 0) == 1

    async def reset_failed_for_parse(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        asset_id: str,
    ) -> bool:
        """重新接单解析时把「失败」主档复位为待解析（只动 ``failed``，不碰其他状态）。"""
        now = datetime.now(UTC)
        result = await session.execute(
            text(
                """
                UPDATE asset_asset
                   SET status = :pending, error_code = NULL, updated_at = :now,
                       revision = revision + 1
                 WHERE tenant_id = :t AND asset_id = :aid
                   AND status = :failed AND deleted_at IS NULL
                """
            ),
            {
                "t": tenant_id,
                "aid": asset_id,
                "pending": AssetStatus.PENDING.value,
                "failed": AssetStatus.FAILED.value,
                "now": to_db_naive(now),
            },
        )
        return (result.rowcount or 0) == 1

    async def soft_delete(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        asset_id: str,
        expected_revision: int,
    ) -> None:
        now = datetime.now(UTC)
        result = await session.execute(
            text(
                """
                UPDATE asset_asset
                   SET deleted_at = :now, status = :del, updated_at = :now,
                       revision = revision + 1
                 WHERE tenant_id = :t AND asset_id = :aid
                   AND revision = :rev AND deleted_at IS NULL
                """
            ),
            {
                "t": tenant_id,
                "aid": asset_id,
                "rev": expected_revision,
                "del": AssetStatus.DELETED.value,
                "now": to_db_naive(now),
            },
        )
        if (result.rowcount or 0) != 1:
            raise ConflictError(message="素材已被修改或不存在，请刷新后重试")

    async def restore(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        asset_id: str,
        expected_revision: int,
        business_node_id: str,
    ) -> None:
        """把软删的素材从回收站恢复（`AS-13` ``mode=restore``）。

        ## ``business_node_id`` 必填：恢复要**重新归属**

        软删只写 ``deleted_at`` + ``status``，**不冻结**原来的
        ``business_node_id``，而恢复是原地 ``UPDATE``。若不给新归属，素材会
        回到软删前的位置——挂在库根上的就永远回库根，于是「项目里的素材数」
        再次对不上（本卡要根除的现象）。所以归属由调用方显式传入，
        仓储不替它猜。

        ## 为什么 ``status`` 一律还原成 ``ready``

        软删只写 ``deleted_at`` + ``status='deleted'``，**没有把软删前的
        status 存到任何列**（``asset_asset`` 的 ``error_code`` 是错误码语义，
        借来存状态会让「为什么失败」的排查失真）。所以恢复只能落回
        ``AssetStatus.READY``。

        精度损失是已知且明确的：软删时是 ``pending``（还在解析）的素材，
        恢复后会显示 ``ready``——解析任务本身已随软删终止，把它标成
        ``pending`` 只会让素材永远卡在「解析中」。

        ## 条件里必须带 ``deleted_at IS NOT NULL``

        对**没删**的素材恢复是客户端状态错乱（或列表过期）。若不加这个条件，
        同一个 ``revision`` 上「恢复」会变成一次无意义的 ``revision + 1``，
        并把一个正常素材的 status 从 ``pending`` 改成 ``ready``——
        等于用恢复接口篡改在用数据。所以必须 409，不能静默成功。
        """
        now = datetime.now(UTC)
        result = await session.execute(
            text(
                """
                UPDATE asset_asset
                   SET deleted_at = NULL, status = :ready,
                       business_node_id = :node, updated_at = :now,
                       revision = revision + 1
                 WHERE tenant_id = :t AND asset_id = :aid
                   AND revision = :rev AND deleted_at IS NOT NULL
                   AND status <> 'deleting'
                """
            ),
            {
                "t": tenant_id,
                "aid": asset_id,
                "rev": expected_revision,
                "ready": AssetStatus.READY.value,
                "node": business_node_id,
                "now": to_db_naive(now),
            },
        )
        if (result.rowcount or 0) != 1:
            raise ConflictError(
                message="素材不在回收站（或已被修改），无法恢复，请刷新后重试",
                reason=ReasonCode.REVISION_CONFLICT,
            )

    async def count_live_duplicates_on_restore(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        library_id: str,
        business_node_id: str,
        sha256: bytes,
        asset_id: str,
    ) -> int:
        """恢复前的唯一性检查：同库同节点是否已有**未删**的同内容素材。

        ## 为什么要查（而不是靠唯一键报错）

        ``asset_asset`` 没有 ``active_name`` 类「软删释放占位」的唯一键，
        唯一的业务唯一键是 ``uk_asset_03613d0 (tenant_id, library_id,
        business_node_id, sha256)``——软删**不释放**它（``deleted_at`` 不在键里，
        MySQL 也不会把整行当 NULL）。而恢复是原地 ``UPDATE``，键值不变，
        因此正常数据下这条查询**永远查不到**。

        仍然要查，是因为「恢复后列表里出现两条一模一样的内容」只有在
        唯一键被绕过时才可能发生（历史数据、手工修数、DDL 变更前的行）。
        真有这种数据时，直接的 ``UPDATE`` 不会报错，用户会看到重复素材
        却得不到任何解释。这里先查出来给 409 + 人话，比「静默成功」
        和「500」都诚实。
        """
        row = (
            await session.execute(
                text(
                    """
                    SELECT COUNT(*) AS n
                      FROM asset_asset
                     WHERE tenant_id = :t AND library_id = :lid
                       AND business_node_id = :node AND sha256 = :sha
                       AND asset_id <> :aid AND deleted_at IS NULL
                    """
                ),
                {
                    "t": tenant_id,
                    "lid": library_id,
                    "node": business_node_id,
                    "sha": sha256,
                    "aid": asset_id,
                },
            )
        ).first()
        if row is None:
            return 0
        # ``Session.execute(...).first()`` 在 SQLAlchemy 2 里是 ``Row``，
        # 在 sqlite 替身里是 dict——两种都取第一列
        return int(row[0] if not isinstance(row, dict) else row["n"])

    async def mark_objects_for_cleanup(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        asset_id: str,
        expected_revision: int,
    ) -> int:
        """把该素材所有版本指向的对象清单标成 ``deleting``（`AS-13` purge 的落地）。

        ## 为什么是 ``asset_object_manifest.status`` 而不是新表/outbox

        1. ``status`` 是 ``VARCHAR(24)`` 的受控业务状态列
           （`db/ddl-DB-02.sql:444`），**不是 ENUM**，所以加一个取值不需要
           改 DDL、也不需要新表。用它表示「这个对象待物理清理」，运维 GC
           按 ``status='deleting'`` 就能捞到。
           **``deleting`` 是本接口引入的新取值**，不是既有枚举里本来就有的
           （DDL 注释只写「具体允许值见本行枚举规则」，未列举；代码里此前
           实际只写过 ``active``）。选它是因为语义直白；**下游 GC 必须认
           这个值**，否则标记无人消费，purge 就又变回假成功。
        2. 不发 outbox 事件：``CeleryTransport`` 只接受
           ``all_task_names()`` 里的任务名，asset 模块**没有**清理任务，
           发 ``sr.asset.cleanup`` 会被判 ``UnroutableDestination`` 直接进
           ``dead`` 表——那是空转的假受理（项目已踩过的坑）。

        只动 ``status <> 'deleted'`` 的行：已经是 ``deleted`` 的对象
        是上一次清理的产物，回退成 ``deleting`` 会让 GC 重复删同一个 key。

        ## 同一条命令里把素材主档置成 ``status='deleting'``

        对象清单标了 ``deleting`` 之后，这一行素材已经**不可恢复**（对象可能
        已被 GC 删掉），但 ``deleted_at`` 仍然是软删时刻的值（`AS-14` / 恢复
        全靠它），只靠对象清单状态的话，回收站列表还会把它列出来当可恢复项
        ——用户点了「清空回收站 / 彻底删除」，刷新列表它还在，看起来没生效。
        所以主档也标成 ``AssetStatus.DELETING``：``list_by_library_filtered_page``
        在 ``deleted_only`` 时不列它（见 ``exclude_cleaning``），恢复也被挡住
        （见 ``request_asset_deletion``）。

        ``WHERE ... deleted_at IS NOT NULL``：只有**已软删**的行才允许被打成
        ``deleting``。``purge`` 对未软删素材会先 ``soft_delete`` 再调这里，
        所以正常路径都满足；这道条件是防「有人对在用素材调它」把一条正常
        素材变成不可见的幽灵行。

        **标记前锁主档并复核** ``deleted_at IS NOT NULL`` / ``status='deleted'``
        / ``revision == expected_revision``，主档 UPDATE 再带一次同样的语句级
        条件并校验 ``rowcount == 1``：清空读到候选后素材可能已被恢复，只看
        manifest 会把活素材的对象标成 deleting（调用方整批回滚兜底）。

        返回**实际被标记的对象数**——0 与 N 都要如实告诉调用方
        （素材可能只有主档、还没有任何版本）。
        """
        now = datetime.now(UTC)
        # 锁顺序：asset_library -> asset_asset -> asset_object_manifest。
        # 必须先把主档锁住并复核 deleted_at/status/revision：清空或单条 purge
        # 读到候选后，该素材可能已被另一事务恢复（deleted_at=NULL）；只看
        # manifest 会把「已恢复的活素材」的对象标成 deleting，主档却没跟着变。
        locked = await lock_row(
            session,
            table="asset_asset",
            scope={"tenant_id": tenant_id, "asset_id": asset_id},
        )
        if (
            locked is None
            or locked.get("deleted_at") is None
            or str(locked.get("status")) != AssetStatus.DELETED.value
            or int(locked.get("revision") or 0) != expected_revision
        ):
            raise ConflictError(
                message="素材已恢复或已被修改，不能标记清理，请刷新后重试",
                reason=ReasonCode.REVISION_CONFLICT,
            )

        result = await session.execute(
            text(
                """
                UPDATE asset_object_manifest
                   SET status = 'deleting', updated_at = :now,
                       revision = revision + 1
                 WHERE tenant_id = :t AND status <> 'deleted'
                   AND object_id IN (
                        SELECT object_id FROM asset_asset_version
                         WHERE tenant_id = :t AND asset_id = :aid
                   )
                """
            ),
            {"t": tenant_id, "aid": asset_id, "now": to_db_naive(now)},
        )
        # 主档 UPDATE 在语句级再带一次 revision/status/deleted_at 条件：
        # 即使前面的锁读被绕过（或隔离级别下读到旧值），rowcount!=1 也会
        # 抛冲突让整批回滚，不会出现「manifest 已是 deleting、主档仍 deleted」。
        updated = await session.execute(
            text(
                """
                UPDATE asset_asset
                   SET status = :deleting, updated_at = :now,
                       revision = revision + 1
                 WHERE tenant_id = :t AND asset_id = :aid
                   AND revision = :rev AND status = 'deleted'
                   AND deleted_at IS NOT NULL
                """
            ),
            {
                "t": tenant_id,
                "aid": asset_id,
                "rev": expected_revision,
                "deleting": AssetStatus.DELETING.value,
                "now": to_db_naive(now),
            },
        )
        if (updated.rowcount or 0) != 1:
            raise ConflictError(
                message="素材状态或修订号已变化，无法标记清理，请刷新后重试",
                reason=ReasonCode.REVISION_CONFLICT,
            )
        return result.rowcount or 0

    async def update_metadata(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        asset_id: str,
        expected_revision: int,
        fields: dict[str, object],
    ) -> int:
        """只改元数据列（`AS-10` PATCH），**不重插主档**；返回更新后的 ``revision``。

        ## 为什么不是「重新 create 一遍」

        ``asset_asset_version`` 与 ``source_revision`` 都指向主档的修订历史。
        重插会换掉 ``asset_id``（或至少换掉行），已登记的版本立刻变成孤儿，
        ``current_version_id`` 指针也跟着悬空。所以只能原地 ``UPDATE``。

        ## ``fields`` 是白名单字典，不是通用 CRUD

        只接受这 6 列：``tags`` / ``project_tags`` / ``category_id`` /
        ``license`` / ``auth_expire`` / ``channels``。别的列（``status``/
        ``sha256``/``current_version_id``）走各自的状态机，不该被 PATCH 顺手改掉。

        用「字段名 → 值」而不是 5 个可选参数，是因为 PATCH 需要区分
        「没传这个字段」（不动）和「传了 null」（清空）——两者在
        ``fields`` 里分别是「键不存在」和「键存在且值为 None」。

        条件里带 ``deleted_at IS NULL``：已软删的素材不能再改元数据，
        否则回收站里的行会被悄悄改写。
        """
        if not fields:
            raise ValidationError(
                message="没有要更新的字段", reason=ReasonCode.VALIDATION_FAILED
            )
        unknown = set(fields) - _ASSET_METADATA_COLUMNS
        if unknown:
            raise ValidationError(
                message=f"不允许更新的列 {sorted(unknown)}",
                reason=ReasonCode.VALIDATION_FAILED,
            )

        assignments: list[str] = []
        params: dict[str, object] = {
            "t": tenant_id,
            "aid": asset_id,
            "rev": expected_revision,
            "now": to_db_naive(datetime.now(UTC)),
        }
        for idx, (column, value) in enumerate(fields.items()):
            holder = f"v{idx}"
            if column in _ASSET_METADATA_JSON_COLUMNS:
                # JSON 列必须显式 CAST，直接绑 str 会被当成普通字符串写入；
                # 这几列都是 ``JSON NOT NULL``，所以「清空」只能写空数组，不能写 NULL
                assignments.append(f"{column} = CAST(:{holder} AS JSON)")
                params[holder] = json.dumps(
                    [] if value is None else value, ensure_ascii=False
                )
            elif column == "auth_expire":
                assignments.append(f"{column} = :{holder}")
                params[holder] = to_db_naive(value) if isinstance(value, datetime) else None
            else:
                assignments.append(f"{column} = :{holder}")
                params[holder] = value

        result = await session.execute(
            text(
                f"""
                UPDATE asset_asset
                   SET {", ".join(assignments)},
                       updated_at = :now,
                       revision = revision + 1
                 WHERE tenant_id = :t AND asset_id = :aid
                   AND revision = :rev AND deleted_at IS NULL
                """
            ),
            params,
        )
        if (result.rowcount or 0) != 1:
            raise ConflictError(message="素材已被修改或不存在，请刷新后重试")
        # 调用方（AS-40 首建同事务续做 set_current_version）需要新修订号做 CAS
        return expected_revision + 1

    async def find_by_file_key(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        library_id: str,
        file_key: str,
    ) -> Asset | None:
        """按对象键查已有主档（`AS-40`「同一 intent 幂等」的去重键）。

        ## 为什么按 ``file_key`` 而不是按 ``upload_intent_id``

        ``asset_asset`` **没有** ``object_id`` 列（DDL 没有，也不该为幂等加一列）。
        而 `AS-08` 每次签名都用 ``build_object_key`` 生成一个全新对象键，
        所以「一个 intent ↔ 一个 ``file_key``」是一对一：按它查重，等价于
        按 intent 查重，且走 ``(tenant_id, library_id)`` 索引。

        ``deleted_at IS NULL``：软删的素材不算「已有」——用户删掉后拿同一个
        intent 重发，应该真的重建一条，而不是返回回收站里的行。
        """
        row = (
            await session.execute(
                text(
                    f"""
                    SELECT {_ASSET_COLUMNS}
                      FROM asset_asset
                     WHERE tenant_id = :t AND library_id = :lid
                       AND file_key = :fkey AND deleted_at IS NULL
                     ORDER BY created_at DESC
                     LIMIT 1
                    """
                ),
                {"t": tenant_id, "lid": library_id, "fkey": file_key},
            )
        ).mappings().first()
        return _row_to_asset(row) if row else None

    async def find_same_content(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        library_id: str,
        business_node_id: str,
        sha256: bytes,
        include_deleted: bool = False,
    ) -> Asset | None:
        """同一节点下的相同内容（DDL 唯一键 ``uk_asset_03613d0``）。

        这一查不是为了「顺手去重」，而是为了避免 **500**：那条唯一键是
        ``(tenant_id, library_id, business_node_id, sha256)``，同一份文件
        用两个 intent 传到同一节点时 INSERT 会撞键。撞键抛的是驱动层
        ``IntegrityError``，对调用方毫无意义（会被包成 500）；先查一次
        才能给出「该节点下已有相同内容素材」这种可读的 409。
        """
        if len(sha256) != 32:
            raise ValidationError(
                message="sha256 必须是 32 字节（BINARY(32)）",
                reason=ReasonCode.VALIDATION_FAILED,
            )
        row = (
            await session.execute(
                text(
                    f"""
                    SELECT {_ASSET_COLUMNS}
                      FROM asset_asset
                     WHERE tenant_id = :t AND library_id = :lid
                       AND business_node_id = :node AND sha256 = :sha
                       {"" if include_deleted else "AND deleted_at IS NULL"}
                     LIMIT 1
                    """
                ),
                {
                    "t": tenant_id,
                    "lid": library_id,
                    "node": business_node_id,
                    "sha": sha256,
                },
            )
        ).mappings().first()
        return _row_to_asset(row) if row else None


class AssetVersionRepository:
    """素材版本（**只插入，不更新载荷**）。"""

    async def binding_for_intent(
        self, session: AsyncSession, *, tenant_id: str, object_id: str,
    ) -> dict | None:
        """Caller holds the manifest lock. Quarantine ambiguous historical bindings."""
        rows = (await session.execute(text(
            "SELECT version_id, asset_id, version_no, first_intent_id, business_node_id, "
            "library_id, workspace_id, file_key, sha256, note FROM asset_asset_version "
            "WHERE tenant_id=:t AND object_id=:oid LIMIT 2"
        ), {"t": tenant_id, "oid": object_id})).mappings().all()
        if len(rows) > 1:
            raise ConflictError(message="上传意图存在多个版本绑定，请先对账")
        return dict(rows[0]) if rows else None

    async def next_version_no(
        self, session: AsyncSession, *, tenant_id: str, asset_id: str
    ) -> int:
        """取下一个版本号（当前最大 + 1）。

        **并发说明**：两请求同时读到同一 max 会撞唯一键。
        正确做法是依赖 DDL 的唯一索引 ``(tenant, asset, version_no)``
        拒第二次，由调用方重试。这里不做加锁——乐观并发比悲观锁更适合。
        """
        cur = (
            await session.execute(
                text(
                    """
                    SELECT COALESCE(MAX(version_no), 0) AS m
                      FROM asset_asset_version
                     WHERE tenant_id = :t AND asset_id = :aid
                    """
                ),
                {"t": tenant_id, "aid": asset_id},
            )
        ).scalar_one()
        return int(cur) + 1

    async def create(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        workspace_id: str,
        library_id: str,
        asset_id: str,
        file_key: str,
        sha256: bytes,
        operator: str,
        object_id: str,
        mime: str,
        business_node_id: str,
        size_bytes: int = 0,
        note: str | None = None,
        license_snapshot: dict | None = None,
        first_intent_id: str | None = None,
    ) -> AssetVersion:
        """插入新版本。

        ``source_revision`` 取当前 asset 的 ``revision``（`26`：
        记录该版本基于哪次主档修订），由调用方传入以免二次查询。
        """
        if len(sha256) != 32:
            raise ValidationError(
                message="sha256 必须是 32 字节", reason=ReasonCode.VALIDATION_FAILED
            )
        vid = _new_id("ver")
        now = datetime.now(UTC)

        # 取 asset 当前 revision 作为 source_revision
        root = await lock_row(session, table="asset_asset",
                              scope={"tenant_id": tenant_id, "asset_id": asset_id})
        src_rev = root["revision"] if root else None
        no = await self.next_version_no(session, tenant_id=tenant_id, asset_id=asset_id)
        if first_intent_id and (no != 1 or first_intent_id != object_id):
            raise ConflictError(message="首版意图不一致")
        if src_rev is None:
            raise NotFoundError(message="素材不存在")

        await session.execute(
            text(
                """
                INSERT INTO asset_asset_version (
                    tenant_id, workspace_id, library_id, version_id, asset_id,
                    version_no, file_key, sha256, size_bytes, note, operator,
                    created_at, updated_at, revision, object_id, mime,
                    license_snapshot, source_revision, business_node_id, first_intent_id
                ) VALUES (
                    :t, :w, :lid, :vid, :aid,
                    :vno, :fkey, :sha, :size, :note, :op,
                    :now, :now, 1, :oid, :mime,
                    CAST(:lic AS JSON), :src, :node, :first
                )
                """
            ),
            {
                "t": tenant_id,
                "w": workspace_id,
                "lid": library_id,
                "vid": vid,
                "aid": asset_id,
                "first": first_intent_id,
                "vno": no,
                "fkey": file_key,
                "sha": sha256,
                "size": size_bytes,
                "note": note,
                "op": operator,
                "now": to_db_naive(now),
                "oid": object_id,
                "mime": mime,
                "lic": json.dumps(license_snapshot or {}, ensure_ascii=False),
                "src": int(src_rev),
                "node": business_node_id,
            },
        )
        log.info(
            "素材版本已插入",
            extra=log_extra(event_name="asset.version.created"),
        )
        return AssetVersion(
            tenant_id=tenant_id,
            workspace_id=workspace_id,
            library_id=library_id,
            version_id=vid,
            asset_id=asset_id,
            version_no=no,
            file_key=file_key,
            sha256=sha256,
            size_bytes=size_bytes,
            operator=operator,
            object_id=object_id,
            mime=mime,
            source_revision=int(src_rev),
            business_node_id=business_node_id,
            created_at=now,
            updated_at=now,
            revision=1,
            note=note,
            license_snapshot=license_snapshot,
        )

    async def get_by_id(
        self,
        session: AsyncSession,
        *,
        version_id: str,
        tenant_id: str | None = None,
        asset_id: str | None = None,
    ) -> AssetVersion | None:
        """按 ``version_id`` 取版本（可选按租户隔离、按 asset 校验）。

        BUG-08：ASR 的 ``source_resolver(asset_id, asset_version_id) → 下载 URL``
        需要从版本拿 ``file_key`` 再预签名。``version_id`` 本身是 96-bit 随机
        不可猜 ID（``ver_<24 hex>``），并同时校验 ``asset_id`` 一致，因此
        解析器路径可不用 tenant；有租户上下文时传 ``tenant_id`` 走租户隔离。
        """
        rows = (
            await session.execute(
                text(
                    """
                    SELECT tenant_id, workspace_id, library_id, version_id, asset_id,
                           version_no, file_key, sha256, size_bytes, note, operator,
                           created_at, updated_at, revision, object_id, mime,
                           license_snapshot, source_revision, business_node_id
                      FROM asset_asset_version
                     WHERE version_id = :vid
                       AND (:t IS NULL OR tenant_id = :t)
                       AND (:aid IS NULL OR asset_id = :aid)
                     LIMIT 1
                    """
                ),
                {"t": tenant_id, "vid": version_id, "aid": asset_id},
            )
        ).mappings().first()
        return _row_to_version(rows) if rows else None

    async def find_by_file_key(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        library_id: str,
        file_key: str,
    ) -> list[AssetVersion]:
        """按对象键找版本（跨素材、跨版本）。

        **BUG-05**：AS-16 原先用主档 ``asset_asset.file_key`` 定位素材；换版后
        主档 ``file_key`` 还是旧键（指针切到 v2 但主档键没变），新版本的键找不到
        素材 → 换版后解析指向错文件 / 解析不了。这里按版本表 ``file_key`` 查，
        返回所有匹配版本（由调用方按版本号精确选，**不猜最新**）。
        """
        rows = (
            await session.execute(
                text(
                    """
                    SELECT tenant_id, workspace_id, library_id, version_id, asset_id,
                           version_no, file_key, sha256, size_bytes, note, operator,
                           created_at, updated_at, revision, object_id, mime,
                           license_snapshot, source_revision, business_node_id
                      FROM asset_asset_version
                     WHERE tenant_id = :t AND library_id = :lib AND file_key = :fk
                     ORDER BY version_no DESC
                    """
                ),
                {"t": tenant_id, "lib": library_id, "fk": file_key},
            )
        ).mappings().all()
        return [_row_to_version(r) for r in rows]

    async def list_for_asset(
        self, session: AsyncSession, *, tenant_id: str, asset_id: str
    ) -> list[AssetVersion]:
        rows = (
            await session.execute(
                text(
                    """
                    SELECT tenant_id, workspace_id, library_id, version_id, asset_id,
                           version_no, file_key, sha256, size_bytes, note, operator,
                           created_at, updated_at, revision, object_id, mime,
                           license_snapshot, source_revision, business_node_id
                      FROM asset_asset_version
                     WHERE tenant_id = :t AND asset_id = :aid
                     ORDER BY version_no DESC
                    """
                ),
                {"t": tenant_id, "aid": asset_id},
            )
        ).mappings().all()
        return [_row_to_version(r) for r in rows]

    async def list_for_asset_page(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        asset_id: str,
        cursor: str | None = None,
        limit: int = 50,
    ) -> tuple[list[AssetVersion], str | None]:
        """列某素材的版本（`AS-39`），带 keyset 游标。

        **为什么排序键从 ``version_no DESC`` 换成 ``created_at DESC,
        version_id DESC``**：游标编码的是 ``created_at`` + 主键，排序键与
        游标键不一致会静默漏行。``version_no`` 在同 asset 内随插入递增，
        与 ``created_at`` 同向，前端看到的顺序不变。

        游标是**不透明游标，前端不得解析或构造，只能原样回传**。
        """
        limit = clamp_limit(limit)
        where, params = cursor_where("version_id", decode_cursor(cursor))
        rows = (
            await session.execute(
                text(
                    f"""
                    SELECT tenant_id, workspace_id, library_id, version_id, asset_id,
                           version_no, file_key, sha256, size_bytes, note, operator,
                           created_at, updated_at, revision, object_id, mime,
                           license_snapshot, source_revision, business_node_id
                      FROM asset_asset_version
                     WHERE tenant_id = :t AND asset_id = :aid
                       {where}
                     ORDER BY created_at DESC, version_id DESC
                     LIMIT :lim
                    """
                ),
                {"t": tenant_id, "aid": asset_id, "lim": limit + 1, **params},
            )
        ).mappings().all()
        return split_page(
            [_row_to_version(r) for r in rows],
            limit,
            id_of=lambda v: v.version_id,
            created_of=lambda v: v.created_at,
        )


# ---------------------------------------------------------------------------
# 行 → 实体
# ---------------------------------------------------------------------------


def _row_to_library(row) -> Library:  # type: ignore[no-untyped-def]
    return Library(
        tenant_id=row["tenant_id"],
        workspace_id=row["workspace_id"],
        library_id=row["library_id"],
        library_name=row["library_name"],
        status=LibraryStatus(row["status"]) if row["status"] in {s.value for s in LibraryStatus} else LibraryStatus.ENABLED,
        created_at=ensure_utc(row["created_at"]),  # type: ignore[arg-type]
        updated_at=ensure_utc(row["updated_at"]),  # type: ignore[arg-type]
        revision=int(row["revision"]),
        description=row["description"],
        deleted_at=ensure_utc(row["deleted_at"]),
        active_name=row["active_name"],
    )


def _row_to_asset(row) -> Asset:  # type: ignore[no-untyped-def]
    return Asset(
        tenant_id=row["tenant_id"],
        workspace_id=row["workspace_id"],
        asset_id=row["asset_id"],
        library_id=row["library_id"],
        asset_type=row["asset_type"],
        file_key=row["file_key"],
        sha256=bytes(row["sha256"]),
        size_bytes=int(row["size_bytes"] or 0),
        status=AssetStatus(row["status"]),
        version=int(row["version"]),
        uploader=row["uploader"],
        rights_status=RightsStatus(row["rights_status"])
        if row["rights_status"] in {r.value for r in RightsStatus}
        else RightsStatus.PENDING,
        business_node_id=row["business_node_id"],
        created_at=ensure_utc(row["created_at"]),  # type: ignore[arg-type]
        updated_at=ensure_utc(row["updated_at"]),  # type: ignore[arg-type]
        revision=int(row["revision"]),
        category_id=row["category_id"],
        duration_sec=float(row["duration_sec"] or 0),
        tags=_json_list(row["tags"]),
        ai_tags=_json_list(row["ai_tags"]),
        license=row["license"],
        auth_expire=ensure_utc(row["auth_expire"]),
        channels=_json_list(row["channels"]),
        commercial=bool(row["commercial"]),
        angles_3d=_json_list(row["angles_3d"]),
        project_tags=_json_list(row["project_tags"]),
        degraded=bool(row["degraded"]),
        error_code=row["error_code"],
        deleted_at=ensure_utc(row["deleted_at"]),
        current_version_id=row["current_version_id"],
    )


def _row_to_version(row) -> AssetVersion:  # type: ignore[no-untyped-def]
    return AssetVersion(
        tenant_id=row["tenant_id"],
        workspace_id=row["workspace_id"],
        library_id=row["library_id"],
        version_id=row["version_id"],
        asset_id=row["asset_id"],
        version_no=int(row["version_no"]),
        file_key=row["file_key"],
        sha256=bytes(row["sha256"]),
        size_bytes=int(row["size_bytes"] or 0),
        operator=row["operator"],
        object_id=row["object_id"],
        mime=row["mime"],
        source_revision=int(row["source_revision"]),
        business_node_id=row["business_node_id"],
        created_at=ensure_utc(row["created_at"]),  # type: ignore[arg-type]
        updated_at=ensure_utc(row["updated_at"]),  # type: ignore[arg-type]
        revision=int(row["revision"]),
        note=row["note"],
        license_snapshot=_json_obj(row["license_snapshot"]),
    )


def _node_row(row) -> dict:  # type: ignore[no-untyped-def]
    """业务节点行 → 字典。``attributes`` 是 ``JSON NOT NULL``，读回必为 dict。"""
    d = dict(row)
    d["attributes"] = _json_obj(d.get("attributes")) or {}
    for key in ("created_at", "updated_at", "deleted_at"):
        d[key] = ensure_utc(d[key])
    return d


class IndexSyncTaskRepository:
    """索引同步任务（``event_id`` 去重 + ``next_attempt_at`` 退避）。"""

    async def park(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        workspace_id: str,
        library_id: str,
        business_node_id: str,
        index_version_id: str,
        source_type: str,
        source_id: str,
        source_revision: int,
        operation: str,
        event_id: str,
        target_tree_revision: int = 0,
    ) -> dict:
        """登记一条索引同步任务。

        ``event_id`` 是来源事件的 id——同一事件不该产生两条同步任务。

        ``operation``：``upsert`` / ``delete``。
        ``target_tree_revision`` 记录入队时的树版本，执行时若树已变
        需要重新取快照（防用旧树算索引）。
        """
        if operation not in {"upsert", "delete"}:
            raise ValidationError(
                message=f"非法 operation {operation}；允许 upsert/delete",
                reason=ReasonCode.VALIDATION_FAILED,
            )
        if source_revision < 1:
            raise ValidationError(
                message="source_revision 必须 >= 1",
                reason=ReasonCode.VALIDATION_FAILED,
            )
        if not event_id.strip():
            raise ValidationError(
                message="event_id 不能为空（去重键）",
                reason=ReasonCode.VALIDATION_FAILED,
            )

        existing = (
            await session.execute(
                text(
                    "SELECT sync_id, status FROM asset_index_sync_task"
                    " WHERE tenant_id = :t AND event_id = :e LIMIT 1"
                ),
                {"t": tenant_id, "e": event_id},
            )
        ).mappings().first()
        if existing:
            return {
                "sync_id": str(existing["sync_id"]),
                "status": str(existing["status"]),
                "duplicate": True,
            }

        sid = _new_id("isync")
        now = datetime.now(UTC)
        await session.execute(
            text(
                "INSERT INTO asset_index_sync_task ("
                " sync_id, tenant_id, workspace_id, library_id, index_version_id,"
                " source_type, source_id, source_revision, operation, event_id,"
                " status, attempts, next_attempt_at, error_code, created_at,"
                " updated_at, revision, business_node_id, target_tree_revision,"
                " applied_tree_revision"
                ") VALUES ("
                " :sid, :t, :w, :lib, :ivid,"
                " :stype, :srid, :srev, :op, :eid,"
                " 'pending', 0, :nxt, NULL, :now,"
                " :now, 1, :node, :ttrev,"
                " NULL)"
            ),
            {
                "sid": sid,
                "t": tenant_id,
                "w": workspace_id,
                "lib": library_id,
                "ivid": index_version_id,
                "stype": source_type,
                "srid": source_id,
                "srev": source_revision,
                "op": operation,
                "eid": event_id,
                "nxt": to_db_naive(now),
                "now": to_db_naive(now),
                "node": business_node_id,
                "ttrev": int(target_tree_revision),
            },
        )
        return {"sync_id": sid, "status": "pending", "duplicate": False}

    async def claim_batch(
        self, session: AsyncSession, *, worker_id: str, limit: int = 50
    ) -> list[dict]:
        """领取一批到期任务。"""
        rows = (
            await session.execute(
                text(
                    "SELECT sync_id, tenant_id, library_id, index_version_id,"
                    " source_type, source_id, source_revision, operation,"
                    " target_tree_revision, attempts"
                    "  FROM asset_index_sync_task"
                    " WHERE status IN ('pending', 'failed') AND next_attempt_at <= :now"
                    " ORDER BY next_attempt_at LIMIT :lim"
                ),
                {"now": to_db_naive(datetime.now(UTC)), "lim": int(limit)},
            )
        ).mappings().all()
        out = []
        for r in rows:
            # 抢占：用 CAS 把 status 置 running
            claimed = await session.execute(
                text(
                    "UPDATE asset_index_sync_task SET status = 'running',"
                    " updated_at = :now, revision = revision + 1"
                    " WHERE sync_id = :s AND status IN ('pending', 'failed')"
                ),
                {"s": r["sync_id"], "now": to_db_naive(datetime.now(UTC))},
            )
            if (claimed.rowcount or 0) == 1:
                out.append(dict(r))
        return out

    async def finish(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        sync_id: str,
        ok: bool,
        applied_tree_revision: int | None = None,
        error_code: str | None = None,
        retry_delay_seconds: int = 30,
    ) -> None:
        """收尾。失败时递增 ``attempts`` 并推迟 ``next_attempt_at``。"""
        now = datetime.now(UTC)
        if ok:
            await session.execute(
                text(
                    "UPDATE asset_index_sync_task SET status = 'succeeded',"
                    " applied_tree_revision = :atrev, error_code = NULL,"
                    " updated_at = :now, revision = revision + 1"
                    " WHERE sync_id = :s AND status = 'running'"
                ),
                {
                    "s": sync_id,
                    "atrev": applied_tree_revision,
                    "now": to_db_naive(now),
                },
            )
        else:
            await session.execute(
                text(
                    "UPDATE asset_index_sync_task SET status = 'failed',"
                    " attempts = attempts + 1, error_code = :ec,"
                    " next_attempt_at = :nxt, updated_at = :now,"
                    " revision = revision + 1"
                    " WHERE sync_id = :s AND status = 'running'"
                ),
                {
                    "s": sync_id,
                    "ec": (error_code or "")[:32],
                    "nxt": to_db_naive(now + timedelta(seconds=retry_delay_seconds)),
                    "now": to_db_naive(now),
                },
            )
