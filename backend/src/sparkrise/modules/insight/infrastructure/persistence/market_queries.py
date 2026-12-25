"""市场查询的 insight 私有仓储（表 ``insight_market_*``，26 DBT-095~098）。

## 为什么用 raw SQL 而不是 ORM

与现有 insight 仓储一致：``text()`` + 显式列白名单，SQL 参数化；排序/过滤
只接受代码白名单。**不得**碰任何非 ``insight_`` 前缀的表（架构测试
``TestModuleTableIsolation`` 会扫）。

## 四张表的分工

| 表 | 角色 |
| --- | --- |
| ``insight_market_query`` | 一次查询意图（幂等键 + 规范参数 hash + 状态 + 引用） |
| ``insight_market_call`` | 每次出站调用（去重/对账/分类/费用） |
| ``insight_market_evidence`` | 有期限的市场证据（按 scope+平台+供应商+内容+窗口+观测时间去重） |
| ``insight_market_budget`` | 硬预算（tenant+purpose+日窗口；发前预占，明确失败才释放） |

## 数据形态（sqlite 兼容）

JSON 列用 ``TEXT`` 存 ``json.dumps``（MySQL ``JSON`` 对 TEXT 写入兼容，
查询时由本模块 ``_jload`` 解出）——与现有仓储同一做法。
"""

from __future__ import annotations

import hashlib
import json
import secrets
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import text

from sparkrise.common.contracts.errors import ConflictError, NotFoundError, ReasonCode


def _new_id(prefix: str) -> str:
    return f"{prefix}_{secrets.token_hex(12)}"


def _j(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _jload(raw: Any) -> Any:
    if raw is None:
        return None
    if isinstance(raw, (dict, list)):
        return raw
    if isinstance(raw, (bytes, bytearray)):
        raw = raw.decode("utf-8", "replace")
    if isinstance(raw, str):
        try:
            return json.loads(raw)
        except ValueError:
            return None
    return raw


def _utcnow() -> datetime:
    return datetime.now(UTC)


def request_hash(payload: dict[str, Any]) -> bytes:
    """规范请求摘要（SHA256，32 字节）——与 BINARY(32) 列一致（既有仓储约定）。"""
    return hashlib.sha256(_j(payload).encode("utf-8")).digest()


class MarketQueryRepository:
    """``insight_market_query``：查询意图行。"""

    TABLE = "insight_market_query"

    async def get(self, session: Any, *, tenant_id: str, query_id: str) -> dict[str, Any] | None:
        row = (
            await session.execute(
                text(
                    f"SELECT * FROM {self.TABLE} WHERE tenant_id = :t AND query_id = :q LIMIT 1"
                ),
                {"t": tenant_id, "q": query_id},
            )
        ).mappings().first()
        return dict(row) if row else None

    async def get_by_idempotency(
        self, session: Any, *, tenant_id: str, actor_account_id: str, idempotency_key: str
    ) -> dict[str, Any] | None:
        row = (
            await session.execute(
                text(
                    f"SELECT * FROM {self.TABLE} WHERE tenant_id = :t AND actor_account_id = :a "
                    "AND command_id = :k LIMIT 1"
                ),
                {"t": tenant_id, "a": actor_account_id, "k": idempotency_key},
            )
        ).mappings().first()
        return dict(row) if row else None

    async def list_awaiting_confirmation(
        self, session: Any, *, tenant_id: str, actor_account_id: str
    ) -> list[dict[str, Any]]:
        """按 ``(tenant, actor)`` 取全部 ``awaiting_confirmation`` 查询（新→旧）。

        暂停闸是 actor 级的提醒确认：不按当前 Idempotency-Key 过滤，
        否则换新键就能绕过 409。走 ``idx_market_query_fingerprint`` 的
        ``(tenant_id, actor_account_id, ...)`` 前缀。
        """
        rows = (
            await session.execute(
                text(
                    f"SELECT * FROM {self.TABLE} WHERE tenant_id = :t "
                    "AND actor_account_id = :a AND status = 'awaiting_confirmation' "
                    "ORDER BY created_at DESC, query_id DESC"
                ),
                {"t": tenant_id, "a": actor_account_id},
            )
        ).mappings().all()
        return [dict(r) for r in rows]

    async def create(
        self,
        session: Any,
        *,
        tenant_id: str,
        workspace_id: str,
        library_id: str | None,
        business_node_id: str | None,
        actor_account_id: str,
        idempotency_key: str,
        purpose: str,
        platform: str,
        provider: str,
        capability: str,
        kind: str,
        params_snapshot: dict[str, Any],
        idem_hash: str,
        expires_at: datetime | None,
        budget_ref: str | None,
        quote_ref: dict[str, Any] | None,
    ) -> dict[str, Any]:
        now = _utcnow()
        qid = _new_id("mkt")
        await session.execute(
            text(
                f"""
                INSERT INTO {self.TABLE} (
                    tenant_id, workspace_id, library_id, business_node_id, query_id,
                    actor_account_id, command_id, purpose, platform, provider,
                    capability, kind, request_hash, params_snapshot, status,
                    session_ref, cursor_ref, attempt, budget_ref, quote_ref,
                    expires_at, created_at, updated_at, revision
                ) VALUES (
                    :t, :w, :lib, :node, :qid,
                    :actor, :ikey, :purpose, :platform, :provider,
                    :cap, :kind, :rhash, CAST(:params AS TEXT), 'accepted',
                    NULL, NULL, 0, :bref, CAST(:qref AS TEXT),
                    :exp, :now, :now, 1
                )
                """
            ),
            {
                "t": tenant_id,
                "w": workspace_id,
                "lib": library_id,
                "node": business_node_id,
                "qid": qid,
                "actor": actor_account_id,
                "ikey": idempotency_key,
                "purpose": purpose,
                "platform": platform,
                "provider": provider,
                "cap": capability,
                "kind": kind,
                "rhash": bytes.fromhex(idem_hash),
                "params": _j(params_snapshot),
                "bref": budget_ref,
                "qref": _j(quote_ref) if quote_ref is not None else None,
                "exp": expires_at.replace(tzinfo=None) if expires_at else None,
                "now": now.replace(tzinfo=None),
            },
        )
        row = await self.get(session, tenant_id=tenant_id, query_id=qid)
        assert row is not None
        return row

    async def update_status(
        self,
        session: Any,
        *,
        tenant_id: str,
        query_id: str,
        expected_revision: int,
        fields: dict[str, Any],
    ) -> dict[str, Any] | None:
        """CAS 更新状态/结果字段（``revision`` 递增）。"""
        allowed = {
            "status",
            "session_ref",
            "cursor_ref",
            "attempt",
            "result_warnings",
            "session_summary",
            "cost_summary",
            "as_of",
            "result_items",
        }
        sets = ["updated_at = :now", "revision = revision + 1"]
        params: dict[str, Any] = {
            "t": tenant_id,
            "q": query_id,
            "rev": expected_revision,
            "now": _utcnow().replace(tzinfo=None),
        }
        for key, value in fields.items():
            if key not in allowed:
                continue
            sets.append(f"{key} = :{key}")
            if key in ("result_warnings", "session_summary", "cost_summary", "result_items") and value is not None:
                params[key] = _j(value)
            elif key == "as_of" and value is not None:
                params[key] = value.replace(tzinfo=None)
            else:
                params[key] = value
        result = await session.execute(
            text(
                f"UPDATE {self.TABLE} SET {', '.join(sets)} "
                "WHERE tenant_id = :t AND query_id = :q AND revision = :rev"
            ),
            params,
        )
        if (result.rowcount or 0) != 1:
            raise ConflictError(
                message="市场查询已被并发修改，请刷新后重试",
                reason=ReasonCode.REVISION_CONFLICT,
            )
        return await self.get(session, tenant_id=tenant_id, query_id=query_id)

    async def list_pending_for_task(self, session: Any, *, limit: int = 50) -> list[dict[str, Any]]:
        rows = (
            await session.execute(
                text(
                    f"SELECT * FROM {self.TABLE} WHERE status IN ('accepted','running') "
                    "ORDER BY created_at ASC, query_id ASC LIMIT :lim"
                ),
                {"lim": int(limit)},
            )
        ).mappings().all()
        return [dict(r) for r in rows]


class MarketCallRepository:
    """``insight_market_call``：每次出站调用记录（唯一 query+attempt）。"""

    TABLE = "insight_market_call"

    async def list_for_query(self, session: Any, *, tenant_id: str, query_id: str) -> list[dict[str, Any]]:
        rows = (
            await session.execute(
                text(
                    f"SELECT * FROM {self.TABLE} WHERE tenant_id = :t AND query_id = :q "
                    "ORDER BY attempt ASC"
                ),
                {"t": tenant_id, "q": query_id},
            )
        ).mappings().all()
        return [dict(r) for r in rows]

    async def next_attempt(self, session: Any, *, tenant_id: str, query_id: str) -> int:
        row = (
            await session.execute(
                text(
                    f"SELECT COALESCE(MAX(attempt), 0) AS m FROM {self.TABLE} "
                    "WHERE tenant_id = :t AND query_id = :q"
                ),
                {"t": tenant_id, "q": query_id},
            )
        ).mappings().first()
        return int(row["m"] or 0) + 1

    async def create(
        self,
        session: Any,
        *,
        tenant_id: str,
        workspace_id: str,
        library_id: str | None,
        business_node_id: str | None,
        query_id: str,
        attempt: int,
        endpoint: str,
        request_digest: str,
        classification: str = "unknown",
        sent_at: datetime | None = None,
        response_sha256: str | None = None,
        cost_credits: Decimal | None = None,
        cost_status: str = "unknown",
        reconcile_state: str = "pending",
    ) -> dict[str, Any]:
        now = _utcnow().replace(tzinfo=None)
        cid = _new_id("mcall")
        await session.execute(
            text(
                f"""
                INSERT INTO {self.TABLE} (
                    tenant_id, workspace_id, library_id, business_node_id, call_id,
                    query_id, attempt, endpoint, request_digest, sent_at,
                    receipt_digest, response_sha256, classification, cost_credits,
                    cost_status, reconcile_state, created_at, updated_at, revision
                ) VALUES (
                    :t, :w, :lib, :node, :cid,
                    :qid, :att, :ep, :rd, :sent,
                    NULL, :rsha, :cls, :cc,
                    :cst, :rs, :now, :now, 1
                )
                """
            ),
            {
                "t": tenant_id,
                "w": workspace_id,
                "lib": library_id,
                "node": business_node_id,
                "cid": cid,
                "qid": query_id,
                "att": attempt,
                "ep": endpoint,
                "rd": bytes.fromhex(request_digest) if isinstance(request_digest, str) and len(request_digest) == 64 else request_digest,
                "sent": sent_at.replace(tzinfo=None) if sent_at else None,
                "rsha": response_sha256,
                "cls": classification,
                "cc": cost_credits,
                "cst": cost_status,
                "rs": reconcile_state,
                "now": now,
            },
        )
        row = (
            await session.execute(
                text(f"SELECT * FROM {self.TABLE} WHERE tenant_id = :t AND call_id = :c"),
                {"t": tenant_id, "c": cid},
            )
        ).mappings().first()
        assert row is not None
        return dict(row)

    async def mark_sent(
        self,
        session: Any,
        *,
        tenant_id: str,
        call_id: str,
        sent_at: datetime,
        request_digest: str,
    ) -> None:
        """受理时已建的 planned call → sent（写发出时间/请求摘要）。"""
        now = _utcnow().replace(tzinfo=None)
        await session.execute(
            text(
                f"UPDATE {self.TABLE} SET reconcile_state = 'sent', sent_at = :sent, "
                "request_digest = :rd, updated_at = :now, revision = revision + 1 "
                "WHERE tenant_id = :t AND call_id = :c AND reconcile_state = 'planned'"
            ),
            {
                "sent": sent_at.replace(tzinfo=None),
                "rd": bytes.fromhex(request_digest) if isinstance(request_digest, str) and len(request_digest) == 64 else request_digest,
                "now": now,
                "t": tenant_id,
                "c": call_id,
            },
        )

    async def finish(
        self,
        session: Any,
        *,
        tenant_id: str,
        call_id: str,
        classification: str,
        response_sha256: str | None = None,
        cost_credits: Decimal | None = None,
        cost_status: str = "unknown",
        reconcile_state: str = "done",
    ) -> None:
        now = _utcnow().replace(tzinfo=None)
        await session.execute(
            text(
                f"UPDATE {self.TABLE} SET classification = :cls, response_sha256 = :rsha, "
                "cost_credits = :cc, cost_status = :cst, reconcile_state = :rs, "
                "updated_at = :now, revision = revision + 1 "
                "WHERE tenant_id = :t AND call_id = :c"
            ),
            {
                "cls": classification,
                "rsha": bytes.fromhex(response_sha256) if isinstance(response_sha256, str) and len(response_sha256) == 64 else response_sha256,
                "cc": cost_credits,
                "cst": cost_status,
                "rs": reconcile_state,
                "now": now,
                "t": tenant_id,
                "c": call_id,
            },
        )


class MarketEvidenceRepository:
    """``insight_market_evidence``：有期限的证据投影。"""

    TABLE = "insight_market_evidence"

    async def list_for_query(self, session: Any, *, tenant_id: str, query_id: str) -> list[dict[str, Any]]:
        rows = (
            await session.execute(
                text(
                    f"SELECT * FROM {self.TABLE} WHERE tenant_id = :t AND query_id = :q "
                    "ORDER BY created_at ASC, evidence_id ASC"
                ),
                {"t": tenant_id, "q": query_id},
            )
        ).mappings().all()
        return [dict(r) for r in rows]

    async def find_existing(
        self,
        session: Any,
        *,
        tenant_id: str,
        platform: str,
        provider: str,
        content_id: str,
        window_start: datetime,
        window_end: datetime,
        caliber_version: str,
        observed_at: datetime,
    ) -> dict[str, Any] | None:
        row = (
            await session.execute(
                text(
                    f"SELECT * FROM {self.TABLE} WHERE tenant_id = :t AND platform = :p "
                    "AND provider = :pv AND content_id = :c AND window_start = :ws "
                    "AND window_end = :we AND caliber_version = :cv AND observed_at = :oa LIMIT 1"
                ),
                {
                    "t": tenant_id,
                    "p": platform,
                    "pv": provider,
                    "c": content_id,
                    "ws": window_start.replace(tzinfo=None),
                    "we": window_end.replace(tzinfo=None),
                    "cv": caliber_version,
                    "oa": observed_at.replace(tzinfo=None),
                },
            )
        ).mappings().first()
        return dict(row) if row else None

    async def create(
        self,
        session: Any,
        *,
        tenant_id: str,
        workspace_id: str,
        library_id: str | None,
        business_node_id: str | None,
        query_id: str,
        call_id: str | None,
        platform: str,
        provider: str,
        content_id: str,
        content_type: str,
        metrics: dict[str, Any],
        observed_at: datetime,
        window_start: datetime,
        window_end: datetime,
        caliber_version: str,
        provider_version: str,
        license_version: str,
        expires_at: datetime | None,
    ) -> dict[str, Any]:
        now = _utcnow().replace(tzinfo=None)
        eid = _new_id("mev")
        await session.execute(
            text(
                f"""
                INSERT INTO {self.TABLE} (
                    tenant_id, workspace_id, library_id, business_node_id, evidence_id,
                    query_id, call_id, platform, provider, content_id, content_type,
                    metrics, observed_at, window_start, window_end, caliber_version,
                    provider_version, license_version, expires_at, created_at,
                    updated_at, revision
                ) VALUES (
                    :t, :w, :lib, :node, :eid,
                    :qid, :cid, :p, :pv, :content, :ctype,
                    CAST(:metrics AS TEXT), :oa, :ws, :we, :cv,
                    :pver, :lver, :exp, :now, :now, 1
                )
                """
            ),
            {
                "t": tenant_id,
                "w": workspace_id,
                "lib": library_id,
                "node": business_node_id,
                "eid": eid,
                "qid": query_id,
                "cid": call_id,
                "p": platform,
                "pv": provider,
                "content": content_id,
                "ctype": content_type,
                "metrics": _j(metrics),
                "oa": observed_at.replace(tzinfo=None),
                "ws": window_start.replace(tzinfo=None),
                "we": window_end.replace(tzinfo=None),
                "cv": caliber_version,
                "pver": provider_version,
                "lver": license_version,
                "exp": expires_at.replace(tzinfo=None) if expires_at else None,
                "now": now,
            },
        )
        row = (
            await session.execute(
                text(f"SELECT * FROM {self.TABLE} WHERE tenant_id = :t AND evidence_id = :e"),
                {"t": tenant_id, "e": eid},
            )
        ).mappings().first()
        assert row is not None
        return dict(row)


class MarketBudgetRepository:
    """``insight_market_budget``：硬预算（``reserved``/``used`` 原子更新）。"""

    TABLE = "insight_market_budget"

    async def get_or_create(
        self,
        session: Any,
        *,
        tenant_id: str,
        purpose: str,
        window_date: date,
        limit_credits: Decimal,
    ) -> dict[str, Any]:
        row = (
            await session.execute(
                text(
                    f"SELECT * FROM {self.TABLE} WHERE tenant_id = :t AND purpose = :p "
                    "AND window_date = :d LIMIT 1"
                ),
                {"t": tenant_id, "p": purpose, "d": window_date.isoformat()},
            )
        ).mappings().first()
        if row:
            return dict(row)
        tenant_tag = hashlib.sha256(tenant_id.encode("utf-8")).hexdigest()[:20]
        bid = f"mbud_{tenant_tag}_{purpose}_{window_date.strftime('%Y%m%d')}"
        now = _utcnow().replace(tzinfo=None)
        try:
            await session.execute(
                text(
                    f"""
                    INSERT INTO {self.TABLE} (
                        tenant_id, budget_id, purpose, window_date, limit_credits,
                        reserved_credits, used_credits, created_at, updated_at, revision
                    ) VALUES (:t, :b, :p, :d, :lim, 0, 0, :now, :now, 1)
                    """
                ),
                {
                    "t": tenant_id,
                    "b": bid,
                    "p": purpose,
                    "d": window_date.isoformat(),
                    "lim": limit_credits,
                    "now": now,
                },
            )
        except Exception:  # noqa: BLE001 - 并发首建撞唯一键 → 重查已有行
            pass
        row = (
            await session.execute(
                text(
                    f"SELECT * FROM {self.TABLE} WHERE tenant_id = :t AND purpose = :p "
                    "AND window_date = :d LIMIT 1"
                ),
                {"t": tenant_id, "p": purpose, "d": window_date.isoformat()},
            )
        ).mappings().first()
        assert row is not None
        return dict(row)

    async def reserve(
        self,
        session: Any,
        *,
        tenant_id: str,
        budget_id: str,
        amount: Decimal,
    ) -> bool:
        """原子预占：``used + reserved + amount <= limit`` 才成功（返回 True）。"""
        result = await session.execute(
            text(
                f"UPDATE {self.TABLE} SET reserved_credits = reserved_credits + :amt, "
                "updated_at = :now, revision = revision + 1 "
                "WHERE tenant_id = :t AND budget_id = :b AND used_credits + reserved_credits + :amt <= limit_credits"
            ),
            {"amt": amount, "now": _utcnow().replace(tzinfo=None), "t": tenant_id, "b": budget_id},
        )
        return (result.rowcount or 0) == 1

    async def settle(self, session: Any, *, tenant_id: str, budget_id: str, amount: Decimal) -> bool:
        """预占 → 已用（``estimated``/``settled`` 明确后调用；一次）。"""
        result = await session.execute(
            text(
                f"UPDATE {self.TABLE} SET reserved_credits = reserved_credits - :amt, "
                "used_credits = used_credits + :amt, updated_at = :now, revision = revision + 1 "
                "WHERE tenant_id = :t AND budget_id = :b AND reserved_credits >= :amt"
            ),
            {"amt": amount, "now": _utcnow().replace(tzinfo=None), "t": tenant_id, "b": budget_id},
        )
        return (result.rowcount or 0) == 1

    async def release(self, session: Any, *, tenant_id: str, budget_id: str, amount: Decimal) -> bool:
        """明确失败才释放预占（unknown/timeout 不调用）。"""
        result = await session.execute(
            text(
                f"UPDATE {self.TABLE} SET reserved_credits = reserved_credits - :amt, "
                "updated_at = :now, revision = revision + 1 "
                "WHERE tenant_id = :t AND budget_id = :b AND reserved_credits >= :amt"
            ),
            {"amt": amount, "now": _utcnow().replace(tzinfo=None), "t": tenant_id, "b": budget_id},
        )
        return (result.rowcount or 0) == 1


__all__ = [
    "MarketBudgetRepository",
    "MarketCallRepository",
    "MarketEvidenceRepository",
    "MarketQueryRepository",
    "NotFoundError",
    "_j",
    "_jload",
    "request_hash",
]
