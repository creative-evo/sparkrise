"""资产领域审核记录写入（``asset_audit_record``，`26` DBT-067）。

只 INSERT，不 UPDATE/DELETE。许可审核（``asset_asset_license`` pending→valid/revoked）
的决策证据落这里，与合规 runner（``compliance_input``/``text``）共用同一张表。

枚举说明（R2 裁决，与合规 runner 同口径，零 ALTER）：``target_type=asset_license``、
``modality=rights`` 是应用层扩展值，`26` 模板枚举尚未含，先应用层写入并登记 CHG，
不改 DDL。
"""

from __future__ import annotations

import hashlib
import json
import secrets
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from sqlalchemy import text

from sparkrise.common.db import to_db_naive
from sparkrise.common.observability.logging import _trace_id_var

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

TARGET_TYPE_LICENSE = "asset_license"
MODALITY_RIGHTS = "rights"
RULE_VERSION_LICENSE = "asset-license-review.v1"


class AssetAuditRepository:
    """写 ``asset_audit_record``（领域审核记录）。"""

    async def record_license_review(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        workspace_id: str | None,
        library_id: str,
        business_node_id: str,
        license_id: str,
        target_revision: int,
        result: str,
        violations: list[str] | None = None,
        evidence_ref: str | None = None,
        decision_note: str | None = None,
        trace_id: str | None = None,
    ) -> str:
        """记一条许可审核决策（``result`` ∈ pass/reject）。返回 audit_id。"""
        audit_id = f"aud_{secrets.token_hex(12)}"
        now = datetime.now(UTC)
        trace = trace_id or _trace_id_var.get() or secrets.token_hex(16)
        viol = violations or []
        decision_hash = hashlib.sha256(
            json.dumps(
                {
                    "target_type": TARGET_TYPE_LICENSE,
                    "target_id": license_id,
                    "result": result,
                    "target_revision": target_revision,
                    "rule_version": RULE_VERSION_LICENSE,
                    "violations": viol,
                    "decision_note": decision_note,
                },
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
            ).encode("utf-8")
        ).digest()
        await session.execute(
            text(
                """
                INSERT INTO asset_audit_record (
                    tenant_id, workspace_id, audit_id, library_id,
                    target_type, target_id, modality, result, violations,
                    created_at, updated_at, revision, target_revision,
                    rule_version, decision_hash, trace_id, business_node_id,
                    evidence_ref
                ) VALUES (
                    :t, :w, :aid, :lib,
                    :ttype, :tid, :mod, :res, CAST(:viol AS JSON),
                    :now, :now, 1, :trev,
                    :rule, :dh, :trace, :node,
                    :eref
                )
                """
            ),
            {
                "t": tenant_id,
                "w": workspace_id,
                "aid": audit_id,
                "lib": library_id,
                "ttype": TARGET_TYPE_LICENSE,
                "tid": license_id,
                "mod": MODALITY_RIGHTS,
                "res": result,
                "viol": json.dumps(viol, ensure_ascii=False),
                "now": to_db_naive(now),
                "trev": target_revision,
                "rule": RULE_VERSION_LICENSE,
                "dh": decision_hash,
                "trace": trace[:64],
                "node": business_node_id,
                "eref": evidence_ref,
            },
        )
        return audit_id


__all__ = ["AssetAuditRepository", "TARGET_TYPE_LICENSE", "MODALITY_RIGHTS"]
