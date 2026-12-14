"""asset 标签与自定义字段仓储。

依据（真实 DDL 反查，2026-12-11）：
- `asset_ai_label_record`：
  唯一键 ``uk_41c957a (tenant, target_type, target_id, target_revision, specification_version)``
- `asset_custom_field_def`：
  唯一键 ``uk_cb29873 (tenant, library, field_name, definition_version)``
- `asset_custom_field_value`：
  唯一键 ``uk_ee9e804 (tenant, field_id, definition_version, owner_service,
  owner_type, owner_id, owner_revision)``

## 三个设计要点

### 1. AI 标签绑定「目标修订」

唯一键含 ``target_revision``。含义：**素材修订后 AI 标签自然失效**
（新修订需要重新打标）。这比「标签永远跟随素材」更严谨——
AI 结果是基于某一版内容产生的，内容变了结论可能不成立。

### 2. 字段定义有版本，值也带版本

``custom_field_def`` 有 ``definition_version``；``custom_field_value``
同时存 ``definition_version`` + ``definition_snapshot``。
含义：改字段定义（如从单选改多选）时**不破坏历史值**——
旧值仍能按其当时的定义解释。

### 3. 值绑定 ``owner_revision``

唯一键含 ``owner_revision``。含义：**owner 每次修订产生一条新值记录**，
而不是原地覆盖。这样能追溯「第 3 版素材的字段值是什么」。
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
from sparkrise.common.observability.logging import log_extra, get_logger
from sparkrise.modules.asset.infrastructure.persistence.pagination import (
    clamp_limit,
    cursor_where,
    decode_cursor,
    split_page,
)

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

log = get_logger("asset.labels")

#: 字段类型白名单（`26` DBT-083 未列举具体值，按语义取）
FIELD_TYPES: frozenset[str] = frozenset(
    {"text", "number", "boolean", "date", "select", "multiselect", "json"}
)

#: 定义状态
FIELD_DEF_STATUS: frozenset[str] = frozenset({"active", "deprecated"})

#: AI 标签目标类型（只允许这几类，防任意字符串）
LABEL_TARGET_TYPES: frozenset[str] = frozenset(
    {"asset", "asset_version", "artifact", "library", "category"}
)


def _new_id(prefix: str) -> str:
    return f"{prefix}_{secrets.token_hex(12)}"


def _json_out(raw: Any) -> Any:
    """JSON 列读出的兼容处理（pymysql 可能返回 str）。"""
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


class AiLabelRepository:
    """AI 标签记录（追加式，绑定目标修订）。"""

    async def add(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        workspace_id: str,
        library_id: str,
        business_node_id: str,
        target_type: str,
        target_id: str,
        target_revision: int,
        label_text: str,
        specification_version: str,
        evidence_hash: bytes,
        evidence_object_id: str | None = None,
        injected_at: datetime | None = None,
    ) -> str:
        """记一条 AI 标签。

        **同一 (target, revision, spec) 只能一条**（唯一键）。
        重复插入时返回 ``ConflictError``——AI 重跑应先生成新 revision。
        """
        if target_type not in LABEL_TARGET_TYPES:
            raise ValidationError(
                message=f"不支持的 label target_type: {target_type}",
                reason=ReasonCode.VALIDATION_FAILED,
            )
        if len(evidence_hash) != 32:
            raise ValidationError(
                message="evidence_hash 必须是 32 字节",
                reason=ReasonCode.VALIDATION_FAILED,
            )
        if not label_text.strip():
            raise ValidationError(
                message="标签文本不能为空", reason=ReasonCode.VALIDATION_FAILED
            )
        if len(label_text) > 512:
            raise ValidationError(
                message="标签文本超过 512 字符",
                reason=ReasonCode.VALIDATION_FAILED,
            )

        dup = (
            await session.execute(
                text(
                    """
                    SELECT 1 FROM asset_ai_label_record
                     WHERE tenant_id = :t AND target_type = :tt AND target_id = :tid
                       AND target_revision = :rev AND specification_version = :sv
                     LIMIT 1
                    """
                ),
                {
                    "t": tenant_id,
                    "tt": target_type,
                    "tid": target_id,
                    "rev": target_revision,
                    "sv": specification_version,
                },
            )
        ).first()
        if dup:
            raise ConflictError(
                message="该目标修订在此规格下已有标签记录"
            )

        lid = _new_id("lbl")
        now = datetime.now(UTC)
        await session.execute(
            text(
                """
                INSERT INTO asset_ai_label_record (
                    tenant_id, workspace_id, label_id, library_id,
                    target_type, target_id, label_text, injected_at,
                    created_at, updated_at, revision,
                    target_revision, specification_version,
                    evidence_object_id, evidence_hash, business_node_id
                ) VALUES (
                    :t, :w, :lid, :lib,
                    :tt, :tid, :txt, :inj,
                    :now, :now, 1,
                    :rev, :sv,
                    :evobj, :evhash, :node
                )
                """
            ),
            {
                "t": tenant_id,
                "w": workspace_id,
                "lid": lid,
                "lib": library_id,
                "tt": target_type,
                "tid": target_id,
                "txt": label_text,
                "inj": to_db_naive(injected_at or now),
                "now": to_db_naive(now),
                "rev": target_revision,
                "sv": specification_version,
                "evobj": evidence_object_id,
                "evhash": evidence_hash,
                "node": business_node_id,
            },
        )
        return lid

    async def list_for_target(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        target_type: str,
        target_id: str,
        revision: int | None = None,
        limit: int = 50,
    ) -> list[dict]:
        """列某目标的标签。``revision=None`` 时取最新修订的。"""
        if revision is None:
            revision = (
                await session.execute(
                    text(
                        """
                        SELECT MAX(target_revision) FROM asset_ai_label_record
                         WHERE tenant_id = :t AND target_type = :tt AND target_id = :tid
                        """
                    ),
                    {"t": tenant_id, "tt": target_type, "tid": target_id},
                )
            ).scalar()

        rows = (
            await session.execute(
                text(
                    """
                    SELECT label_id, target_type, target_id, target_revision,
                           label_text, specification_version, injected_at,
                           evidence_object_id, created_at, revision
                      FROM asset_ai_label_record
                     WHERE tenant_id = :t AND target_type = :tt AND target_id = :tid
                       AND target_revision = :rev
                     ORDER BY created_at
                     LIMIT :lim
                    """
                ),
                {
                    "t": tenant_id,
                    "tt": target_type,
                    "tid": target_id,
                    "rev": int(revision or 0),
                    "lim": limit,
                },
            )
        ).mappings().all()
        return [
            {
                **dict(r),
                "injected_at": ensure_utc(r["injected_at"]),
                "created_at": ensure_utc(r["created_at"]),
            }
            for r in rows
        ]


class CustomFieldRepository:
    """自定义字段定义与值。"""

    async def define(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        workspace_id: str,
        library_id: str,
        business_node_id: str,
        field_name: str,
        field_type: str,
        validation_schema: dict | None = None,
        required: bool = False,
    ) -> dict:
        """定义字段（版本从 1 开始）。

        同名同版本重复会 ``ConflictError``——要改定义请用 ``redefine()``。
        """
        if field_type not in FIELD_TYPES:
            raise ValidationError(
                message=f"不支持的字段类型 {field_type}；允许 {sorted(FIELD_TYPES)}",
                reason=ReasonCode.VALIDATION_FAILED,
            )
        if not field_name.strip() or len(field_name) > 255:
            raise ValidationError(
                message="字段名非法", reason=ReasonCode.VALIDATION_FAILED
            )

        cur = (
            await session.execute(
                text(
                    """
                    SELECT MAX(definition_version) FROM asset_custom_field_def
                     WHERE tenant_id = :t AND library_id = :lib AND field_name = :n
                    """
                ),
                {"t": tenant_id, "lib": library_id, "n": field_name},
            )
        ).scalar()
        version = int(cur or 0) + 1

        fid = _new_id("fld")
        now = datetime.now(UTC)
        await session.execute(
            text(
                """
                INSERT INTO asset_custom_field_def (
                    tenant_id, workspace_id, field_id, library_id,
                    field_name, field_type, required,
                    created_at, updated_at, revision,
                    definition_version, validation_schema, status, business_node_id
                ) VALUES (
                    :t, :w, :fid, :lib,
                    :n, :ftype, :req,
                    :now, :now, 1,
                    :ver, CAST(:vs AS JSON), 'active', :node
                )
                """
            ),
            {
                "t": tenant_id,
                "w": workspace_id,
                "fid": fid,
                "lib": library_id,
                "n": field_name,
                "ftype": field_type,
                "req": 1 if required else 0,
                "now": to_db_naive(now),
                "ver": version,
                "vs": json.dumps(validation_schema or {}, ensure_ascii=False),
                "node": business_node_id,
            },
        )
        return {
            "field_id": fid,
            "field_name": field_name,
            "field_type": field_type,
            "definition_version": version,
            "status": "active",
            "required": required,
        }

    async def get_active_def(
        self, session: AsyncSession, *, tenant_id: str, library_id: str, field_name: str
    ) -> dict | None:
        """取某字段的最新 active 定义。"""
        row = (
            await session.execute(
                text(
                    """
                    SELECT field_id, field_name, field_type, required,
                           definition_version, validation_schema, status,
                           created_at, updated_at, revision
                      FROM asset_custom_field_def
                     WHERE tenant_id = :t AND library_id = :lib AND field_name = :n
                       AND status = 'active'
                     ORDER BY definition_version DESC
                     LIMIT 1
                    """
                ),
                {"t": tenant_id, "lib": library_id, "n": field_name},
            )
        ).mappings().first()
        if not row:
            return None
        return {
            **dict(row),
            "validation_schema": _json_out(row["validation_schema"]),
            "created_at": ensure_utc(row["created_at"]),
            "updated_at": ensure_utc(row["updated_at"]),
        }

    async def get_def_by_id(
        self, session: AsyncSession, *, tenant_id: str, field_id: str
    ) -> dict | None:
        row = (
            await session.execute(
                text(
                    """
                    SELECT field_id, library_id, field_name, field_type, required,
                           definition_version, validation_schema, status, business_node_id
                      FROM asset_custom_field_def
                     WHERE tenant_id = :t AND field_id = :fid
                     LIMIT 1
                    """
                ),
                {"t": tenant_id, "fid": field_id},
            )
        ).mappings().first()
        if not row:
            return None
        return {
            **dict(row),
            "validation_schema": _json_out(row["validation_schema"]),
        }

    async def set_value(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        workspace_id: str,
        library_id: str,
        business_node_id: str,
        field_id: str,
        owner_type: str,
        owner_id: str,
        owner_service: str,
        owner_revision: int,
        value: Any,
    ) -> str:
        """写字段值。

        **带 ``definition_snapshot``**：把当时生效的定义快照一并存下，
        这样即使定义后来改了，历史值也能被正确解释（`26` 的设计意图）。

        **同 (field, definition_version, owner, owner_revision) 唯一**：
        owner 修订后产生新记录，不覆盖旧值。
        """
        d = await self.get_def_by_id(session, tenant_id=tenant_id, field_id=field_id)
        if d is None:
            raise NotFoundError(message="字段定义不存在")
        if d["status"] != "active":
            raise ValidationError(
                message="字段定义已废弃，不能再写值",
                reason=ReasonCode.VALIDATION_FAILED,
            )

        snapshot = {
            "field_name": d["field_name"],
            "field_type": d["field_type"],
            "definition_version": d["definition_version"],
            "required": bool(d["required"]),
            "validation_schema": d["validation_schema"],
        }

        vid = _new_id("cfv")
        now = datetime.now(UTC)
        await session.execute(
            text(
                """
                INSERT INTO asset_custom_field_value (
                    tenant_id, workspace_id, library_id, field_id,
                    owner_type, owner_id, field_value,
                    created_at, updated_at, revision, value_id,
                    definition_version, owner_service, owner_revision,
                    definition_snapshot, business_node_id
                ) VALUES (
                    :t, :w, :lib, :fid,
                    :otype, :oid, CAST(:val AS JSON),
                    :now, :now, 1, :vid,
                    :dv, :svc, :orev,
                    CAST(:snap AS JSON), :node
                )
                """
            ),
            {
                "t": tenant_id,
                "w": workspace_id,
                "lib": library_id,
                "fid": field_id,
                "otype": owner_type,
                "oid": owner_id,
                "val": json.dumps(value, ensure_ascii=False),
                "now": to_db_naive(now),
                "vid": vid,
                "dv": int(d["definition_version"]),
                "svc": owner_service,
                "orev": owner_revision,
                "snap": json.dumps(snapshot, ensure_ascii=False),
                "node": business_node_id,
            },
        )
        return vid

    async def get_values(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        owner_type: str,
        owner_id: str,
        owner_revision: int | None = None,
    ) -> list[dict]:
        """取某 owner 的字段值。

        ``owner_revision=None`` 时取最新一轮（每个字段取最大 owner_revision）。
        """
        if owner_revision is None:
            rows = (
                await session.execute(
                    text(
                        """
                        SELECT v.value_id, v.field_id, v.field_value, v.owner_revision,
                               v.definition_version, v.definition_snapshot,
                               v.owner_service, d.field_name, d.field_type
                          FROM asset_custom_field_value v
                          JOIN asset_custom_field_def d
                            ON d.tenant_id = v.tenant_id AND d.field_id = v.field_id
                         WHERE v.tenant_id = :t AND v.owner_type = :otype
                           AND v.owner_id = :oid
                           AND v.owner_revision = (
                               SELECT MAX(v2.owner_revision)
                                 FROM asset_custom_field_value v2
                                WHERE v2.tenant_id = v.tenant_id
                                  AND v2.field_id = v.field_id
                                  AND v2.owner_type = v.owner_type
                                  AND v2.owner_id = v.owner_id
                           )
                        """
                    ),
                    {"t": tenant_id, "otype": owner_type, "oid": owner_id},
                )
            ).mappings().all()
        else:
            rows = (
                await session.execute(
                    text(
                        """
                        SELECT v.value_id, v.field_id, v.field_value, v.owner_revision,
                               v.definition_version, v.definition_snapshot,
                               v.owner_service, d.field_name, d.field_type
                          FROM asset_custom_field_value v
                          JOIN asset_custom_field_def d
                            ON d.tenant_id = v.tenant_id AND d.field_id = v.field_id
                         WHERE v.tenant_id = :t AND v.owner_type = :otype
                           AND v.owner_id = :oid AND v.owner_revision = :orev
                        """
                    ),
                    {
                        "t": tenant_id,
                        "otype": owner_type,
                        "oid": owner_id,
                        "orev": owner_revision,
                    },
                )
            ).mappings().all()

        return [
            {
                **dict(r),
                "field_value": _json_out(r["field_value"]),
                "definition_snapshot": _json_out(r["definition_snapshot"]),
            }
            for r in rows
        ]

    async def list_defs(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        library_id: str,
        status: str | None = "active",
        cursor: str | None = None,
        limit: int = 50,
    ) -> tuple[list[dict], str | None]:
        """列本库字段定义（`AS-23` GET）。

        ## 只列每个字段的**最新**定义版本

        同名字段每改一次定义就插一条 ``definition_version + 1``
        （`AS-23`「更新定义冻结历史解释快照」）。列表要回答的是
        「现在有哪些字段、当前定义是什么」，把历史版本也列出来会让
        同一字段出现十几次。

        取最新版用 ``definition_version = (SELECT MAX(...) ...)`` 相关子查询，
        不靠应用侧去重——否则分页会把「同一字段的旧版本」当成独立行占位。

        ``status=None`` 表示不限状态（含 ``deprecated``）；
        默认只列 ``active``，因为停用字段不该出现在录入表单里。

        ## 游标

        ``"<created_at ISO>|<field_id>"`` 是**不透明游标，前端不得解析或构造，
        只能原样回传**。
        """
        limit = clamp_limit(limit)
        where, params = cursor_where("field_id", decode_cursor(cursor))
        status_filter = ""
        if status is not None:
            status_filter = "AND d.status = :status"
            params["status"] = status
        rows = (
            await session.execute(
                text(
                    f"""
                    SELECT d.field_id, d.library_id, d.field_name, d.field_type,
                           d.required, d.definition_version, d.validation_schema,
                           d.status, d.business_node_id, d.created_at, d.updated_at,
                           d.revision
                      FROM asset_custom_field_def d
                     WHERE d.tenant_id = :t AND d.library_id = :lib
                       {status_filter}
                       AND d.definition_version = (
                               SELECT MAX(d2.definition_version)
                                 FROM asset_custom_field_def d2
                                WHERE d2.tenant_id = d.tenant_id
                                  AND d2.library_id = d.library_id
                                  AND d2.field_name = d.field_name)
                       {where}
                     ORDER BY d.created_at DESC, d.field_id DESC
                     LIMIT :lim
                    """
                ),
                {"t": tenant_id, "lib": library_id, "lim": limit + 1, **params},
            )
        ).mappings().all()
        items = [
            {
                **dict(r),
                "required": bool(r["required"]),
                "validation_schema": _json_out(r["validation_schema"]) or {},
                "created_at": ensure_utc(r["created_at"]),
                "updated_at": ensure_utc(r["updated_at"]),
            }
            for r in rows
        ]
        return split_page(
            items,
            limit,
            id_of=lambda d: str(d["field_id"]),
            created_of=lambda d: d["created_at"],
        )
