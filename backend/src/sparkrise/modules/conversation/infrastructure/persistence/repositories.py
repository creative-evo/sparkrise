"""会话 / 轮次 / 消息。

**模块边界**：本文件只操作 ``conversation_*`` 表。
跨模块数据通过 typed port 或本地 Outbox/Inbox，禁止跨模块 SQL。
"""

from __future__ import annotations

import hashlib
import json
import secrets
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

from sqlalchemy import text

from sparkrise.common.contracts.errors import (
    ConflictError,
    NotFoundError,
    ReasonCode,
    ValidationError,
)
from sparkrise.common.db import ensure_utc, to_db_naive
from sparkrise.common.db_cas import CasSpec, cas_update
from sparkrise.common.observability.logging import get_logger, log_extra

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

log = get_logger("conversation.repo")

#: 会话状态
CONVERSATION_STATUS: frozenset[str] = frozenset(
    {"active", "archived", "purging", "purged"}
)

#: 轮次状态
TURN_STATUS: frozenset[str] = frozenset(
    {"accepted", "running", "succeeded", "failed", "cancelled"}
)

#: 消息角色
MESSAGE_ROLES: frozenset[str] = frozenset({"user", "assistant", "system", "tool"})

#: 消息状态
MESSAGE_STATUS: frozenset[str] = frozenset(
    {"streaming", "completed", "failed", "redacted"}
)

def _new_id(prefix: str) -> str:
    return f"{prefix}_{secrets.token_hex(12)}"


def _j(value: Any) -> str:
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        default=lambda o: o.isoformat() if isinstance(o, datetime) else str(o),
    )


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


def _hash32(data: Any) -> bytes:
    raw = data if isinstance(data, (bytes, bytearray)) else _j(data).encode("utf-8")
    return hashlib.sha256(raw).digest()


class ConversationRepository:
    """会话（``next_message_seq`` / ``next_turn_no`` 原子计数器）。"""

    async def create(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        workspace_id: str,
        library_id: str,
        business_node_id: str,
        owner_account_id: str,
        title: str,
        scope_snapshot: dict,
        status: str = "active",
    ) -> dict:
        """建会话。

        ## `next_message_seq` / `next_turn_no` 从 1 开始

        它们是**原子计数器**，消息与轮次都从这里取值，
        不用 `MAX+1`——会话消息高频写入，`MAX+1` 并发下撞键概率高。
        """
        if not title.strip():
            raise ValidationError(
                message="title 不能为空", reason=ReasonCode.VALIDATION_FAILED
            )
        if status not in CONVERSATION_STATUS:
            raise ValidationError(
                message=f"非法 status {status}；允许 {sorted(CONVERSATION_STATUS)}",
                reason=ReasonCode.VALIDATION_FAILED,
            )
        cid = _new_id("conv")
        now = datetime.now(UTC)
        await session.execute(
            text(
                "INSERT INTO conversation_conversation ("
                " conversation_id, tenant_id, workspace_id, library_id,"
                " business_node_id, owner_account_id, title, status,"
                " next_message_seq, next_turn_no, privacy_epoch, scope_snapshot,"
                " deleted_at, purge_after, purged_at, created_at, updated_at,"
                " revision"
                ") VALUES ("
                " :cid, :t, :w, :lib,"
                " :node, :owner, :title, :st,"
                " 1, 1, 1, CAST(:snap AS JSON),"
                " NULL, NULL, NULL, :now, :now,"
                " 1)"
            ),
            {
                "cid": cid,
                "t": tenant_id,
                "w": workspace_id,
                "lib": library_id,
                "node": business_node_id,
                "owner": owner_account_id,
                "title": title[:200],
                "st": status,
                "snap": _j(scope_snapshot),
                "now": to_db_naive(now),
            },
        )
        return {"conversation_id": cid, "status": status, "revision": 1}

    async def alloc_turn_no(
        self, session: AsyncSession, *, tenant_id: str, conversation_id: str
    ) -> int:
        """原子分配下一个 ``turn_no``。

        ``UPDATE ... SET next_turn_no = next_turn_no + 1`` 是原子的，
        数据库保证同一会话的 turn_no 不重。

        **返回的是分配前的值**（即本次可用编号）。
        """
        result = await session.execute(
            text(
                "UPDATE conversation_conversation"
                "   SET next_turn_no = next_turn_no + 1, updated_at = :now,"
                "       revision = revision + 1"
                " WHERE tenant_id = :t AND conversation_id = :c"
            ),
            {"t": tenant_id, "c": conversation_id, "now": to_db_naive(datetime.now(UTC))},
        )
        if (result.rowcount or 0) != 1:
            raise NotFoundError(message="会话不存在")
        cur = (
            await session.execute(
                text(
                    "SELECT next_turn_no FROM conversation_conversation"
                    " WHERE tenant_id = :t AND conversation_id = :c"
                ),
                {"t": tenant_id, "c": conversation_id},
            )
        ).scalar_one()
        return int(cur) - 1

    async def alloc_message_seq(
        self, session: AsyncSession, *, tenant_id: str, conversation_id: str
    ) -> int:
        """原子分配下一个 ``seq``。返回分配前的值。"""
        result = await session.execute(
            text(
                "UPDATE conversation_conversation"
                "   SET next_message_seq = next_message_seq + 1, updated_at = :now,"
                "       revision = revision + 1"
                " WHERE tenant_id = :t AND conversation_id = :c"
            ),
            {"t": tenant_id, "c": conversation_id, "now": to_db_naive(datetime.now(UTC))},
        )
        if (result.rowcount or 0) != 1:
            raise NotFoundError(message="会话不存在")
        cur = (
            await session.execute(
                text(
                    "SELECT next_message_seq FROM conversation_conversation"
                    " WHERE tenant_id = :t AND conversation_id = :c"
                ),
                {"t": tenant_id, "c": conversation_id},
            )
        ).scalar_one()
        return int(cur) - 1

    async def get_for_owner(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        owner_account_id: str,
        conversation_id: str,
    ) -> dict | None:
        """按「租户 + **本人** + 会话」取会话。

        `03` §11：「所有权永不转让」「不可访问与不存在统一 404」。
        所以越权与不存在都回 ``None``，由路由统一抛 404——
        不能区分「不是你的」和「没有这个」，否则能探测别人有没有会话。
        """
        row = await self.get(
            session, tenant_id=tenant_id, conversation_id=conversation_id
        )
        if row is None:
            return None
        if str(row.get("owner_account_id")) != owner_account_id:
            return None
        return row

    async def list_for_owner(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        owner_account_id: str,
        after_created_at: datetime | None = None,
        after_conversation_id: str | None = None,
        workspace_id: str | None = None,
        library_id: str | None = None,
        allowed_node_ids: frozenset[str] | None = None,
        include_deleted: bool = False,
        limit: int = 20,
    ) -> list[dict]:
        """本人会话列表（``created_at DESC, conversation_id DESC`` 游标）。

        **不用 offset**：会话列表会随新建/删除频繁变动，offset 分页
        在第 2 页必然重复或漏行。游标只依赖「上一页最后一行的排序键」。

        ``owner_account_id`` 在 SQL 里过滤而不是取回后再比对——
        少一次行传输，也不会有人后续不小心把比对删掉。
        """
        where = ["tenant_id = :t", "owner_account_id = :o"]
        params: dict[str, Any] = {
            "t": tenant_id,
            "o": owner_account_id,
            "lim": int(limit),
        }
        if allowed_node_ids is not None:
            if not allowed_node_ids or workspace_id is None or library_id is None:
                return []
            where.extend(["workspace_id=:w", "library_id=:lib"])
            params.update(w=workspace_id, lib=library_id)
            keys = []
            for i, node in enumerate(sorted(allowed_node_ids)):
                key = f"node{i}"
                params[key] = node
                keys.append(":" + key)
            where.append("business_node_id IN (" + ",".join(keys) + ")")
        if not include_deleted:
            where.append("deleted_at IS NULL")
        if after_created_at is not None and after_conversation_id is not None:
            where.append("(created_at, conversation_id) < (:ca, :cid)")
            params["ca"] = to_db_naive(after_created_at)
            params["cid"] = after_conversation_id
        rows = (
            await session.execute(
                text(
                    "SELECT conversation_id, workspace_id, library_id,"
                    " business_node_id, owner_account_id, title, status,"
                    " next_message_seq, next_turn_no, deleted_at, purge_after,"
                    " created_at, revision"
                    "  FROM conversation_conversation"
                    f" WHERE {' AND '.join(where)}"
                    " ORDER BY created_at DESC, conversation_id DESC LIMIT :lim"
                ),
                params,
            )
        ).mappings().all()
        out = []
        for r in rows:
            d = dict(r)
            for k in ("deleted_at", "purge_after", "created_at"):
                if d.get(k) is not None:
                    d[k] = ensure_utc(d[k])
            out.append(d)
        return out

    async def patch_fields(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        conversation_id: str,
        expected_revision: int,
        assignments: dict[str, Any],
    ) -> None:
        """改标题 / 归档等非结构性字段（CAS）。

        只接受 ``title`` / ``status`` 两个键——``owner_account_id`` 永不可改
        （所有权永不转让），``deleted_at`` 只走 ``soft_delete`` 保持单一入口。
        """
        allowed = {"title", "status"}
        unknown = set(assignments) - allowed
        if unknown:
            raise ValidationError(
                message=f"不可直接修改字段 {sorted(unknown)}",
                reason=ReasonCode.VALIDATION_FAILED,
            )
        spec = CasSpec(
            table="conversation_conversation",
            scope={"tenant_id": tenant_id, "conversation_id": conversation_id},
            assignments=assignments,
            extra_where=["deleted_at IS NULL"],
        )
        await cas_update(
            session, spec, expected_revision=expected_revision,
            conflict_message="会话已被修改或已删除",
        )

    async def soft_delete(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        conversation_id: str,
        expected_revision: int,
        purge_delay_days: int = 30,
    ) -> None:
        """软删除并设定清理时间。

        **``purge_after`` 而不是立即删**：删除要有冷静期，
        误删可恢复；也便于满足「删除后仍有保留期」的合规要求。
        """
        now = datetime.now(UTC)
        spec = CasSpec(
            table="conversation_conversation",
            scope={"tenant_id": tenant_id, "conversation_id": conversation_id},
            assignments={
                "status": "archived",
                "deleted_at": to_db_naive(now),
                "purge_after": to_db_naive(
                    now + timedelta(days=purge_delay_days)
                ),
            },
            extra_where=["deleted_at IS NULL"],
        )
        await cas_update(
            session, spec, expected_revision=expected_revision,
            conflict_message="会话已删除或已被修改",
        )

    async def list_purgeable(
        self, session: AsyncSession, *, limit: int = 50
    ) -> list[dict]:
        """列出到期可物理清理的会话。"""
        rows = (
            await session.execute(
                text(
                    "SELECT tenant_id, conversation_id, owner_account_id, purge_after"
                    "  FROM conversation_conversation"
                    " WHERE deleted_at IS NOT NULL AND purged_at IS NULL"
                    "   AND purge_after IS NOT NULL AND purge_after <= :now"
                    " ORDER BY purge_after LIMIT :lim"
                ),
                {"now": to_db_naive(datetime.now(UTC)), "lim": int(limit)},
            )
        ).mappings().all()
        return [{**dict(r), "purge_after": ensure_utc(r["purge_after"])} for r in rows]

    async def get(
        self, session: AsyncSession, *, tenant_id: str, conversation_id: str
    ) -> dict | None:
        row = (
            await session.execute(
                text(
                    "SELECT conversation_id, tenant_id, workspace_id, library_id,"
                    " business_node_id, owner_account_id, title, status,"
                    " next_message_seq, next_turn_no, privacy_epoch,"
                    " scope_snapshot, deleted_at, purge_after, purged_at,"
                    " created_at, revision"
                    "  FROM conversation_conversation"
                    " WHERE tenant_id = :t AND conversation_id = :c"
                ),
                {"t": tenant_id, "c": conversation_id},
            )
        ).mappings().first()
        if not row:
            return None
        d = dict(row)
        d["scope_snapshot"] = _json_out(d["scope_snapshot"])
        for k in ("deleted_at", "purge_after", "purged_at", "created_at"):
            if d.get(k) is not None:
                d[k] = ensure_utc(d[k])
        return d


class ConversationTurnRepository:
    """会话轮次（**``active_conversation_id`` 保证同时只有一轮在跑**）。"""

    async def create(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        conversation_id: str,
        turn_id: str,
        turn_no: int,
        run_id: str,
        owner_account_id: str,
        request_payload: dict,
        context_message_ids: list[str],
        context_hash_payload: dict,
        accepted_privacy_epoch: int,
        workspace_id: str,
        library_id: str,
        business_node_id: str,
        configuration_refs: dict | None = None,
        status: str = "accepted",
    ) -> dict:
        """建轮次。

        ## ``uk (tenant, owner, active_conversation_id)`` 的唯一价值

        ``active_conversation_id`` 只在轮次**进行中**非 NULL，
        结束后置 NULL。这样「一个用户同时只有一轮在跑」由数据库保证。

        **防的是连点**：用户连点两次发送，第二个请求撞唯一键被拒，
        不会产生两轮并行生成（双倍计费 + 消息乱序）。

        ## ``context_hash`` 与 ``context_message_ids`` 都要

        id 清单可读、hash 可校验。消息被脱敏后内容变了 hash 对不上，
        但 id 清单还在，仍可追溯「当时用的是哪几条」。
        """
        if turn_no < 1:
            raise ValidationError(
                message="turn_no 必须 >= 1", reason=ReasonCode.VALIDATION_FAILED
            )
        if status not in TURN_STATUS:
            raise ValidationError(
                message=f"非法 status {status}；允许 {sorted(TURN_STATUS)}",
                reason=ReasonCode.VALIDATION_FAILED,
            )
        if accepted_privacy_epoch < 1:
            raise ValidationError(
                message="accepted_privacy_epoch 必须 >= 1",
                reason=ReasonCode.VALIDATION_FAILED,
            )

        now = datetime.now(UTC)
        await session.execute(
            text(
                "INSERT INTO conversation_conversation_turn ("
                " turn_id, tenant_id, workspace_id, library_id, business_node_id,"
                " owner_account_id, conversation_id, turn_no, run_id,"
                " request_hash, status, active_conversation_id,"
                " context_message_ids, context_hash, configuration_refs,"
                " accepted_privacy_epoch, failure_code, created_at, updated_at,"
                " revision"
                ") VALUES ("
                " :tid, :t, :w, :lib, :node,"
                " :owner, :cid, :tno, :rid,"
                " :rhash, :st, :acid,"
                " CAST(:ctx AS JSON), :chash, CAST(:crefs AS JSON),"
                " :pepoch, NULL, :now, :now,"
                " 1)"
            ),
            {
                "tid": turn_id,
                "t": tenant_id,
                "w": workspace_id,
                "lib": library_id,
                "node": business_node_id,
                "owner": owner_account_id,
                "cid": conversation_id,
                "tno": turn_no,
                "rid": run_id,
                "rhash": _hash32(request_payload),
                "st": status,
                # 非终态时占用「活跃槽」，终态置 NULL 释放
                "acid": conversation_id if status in {"accepted", "running"} else None,
                "ctx": _j(context_message_ids),
                "chash": _hash32(context_hash_payload),
                "crefs": _j(configuration_refs or {}),
                "pepoch": accepted_privacy_epoch,
                "now": to_db_naive(now),
            },
        )
        return {"turn_id": turn_id, "turn_no": turn_no, "status": status, "revision": 1}

    async def finish(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        turn_id: str,
        status: str,
        expected_revision: int,
        failure_code: str | None = None,
    ) -> None:
        """结束轮次。**必须清 ``active_conversation_id``**。

        忘了清 → 该用户永远无法发起下一轮（唯一键一直占着），
        而且不会抛异常。
        """
        if status not in {"succeeded", "failed", "cancelled"}:
            raise ValidationError(
                message="finish 只接受 succeeded/failed/cancelled",
                reason=ReasonCode.VALIDATION_FAILED,
            )
        spec = CasSpec(
            table="conversation_conversation_turn",
            scope={"tenant_id": tenant_id, "turn_id": turn_id},
            assignments={
                "status": status,
                # **关键：释放活跃槽**
                "active_conversation_id": None,
                "failure_code": failure_code,
            },
            extra_where=["status IN ('accepted', 'running')"],
        )
        await cas_update(
            session, spec, expected_revision=expected_revision,
            conflict_message="轮次已结束或已被修改",
        )

    async def get(
        self, session: AsyncSession, *, tenant_id: str, turn_id: str
    ) -> dict | None:
        row = (
            await session.execute(
                text(
                    "SELECT turn_id, conversation_id, turn_no, run_id, status,"
                    " active_conversation_id, context_message_ids, failure_code,"
                    " accepted_privacy_epoch, created_at, revision"
                    "  FROM conversation_conversation_turn"
                    " WHERE tenant_id = :t AND turn_id = :tid"
                ),
                {"t": tenant_id, "tid": turn_id},
            )
        ).mappings().first()
        if not row:
            return None
        d = dict(row)
        d["context_message_ids"] = _json_out(d["context_message_ids"]) or []
        d["created_at"] = ensure_utc(d["created_at"])
        return d


class ConversationMessageRepository:
    """会话消息（``seq`` 从会话计数器取）。"""

    async def append(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        conversation_id: str,
        turn_id: str,
        message_id: str,
        seq: int,
        role: str,
        content_text: str,
        owner_account_id: str,
        workspace_id: str,
        library_id: str,
        business_node_id: str,
        citations: list[dict] | None = None,
        status: str = "completed",
    ) -> dict:
        """追加消息。

        ## 两个唯一键的分工

        | 键 | 防什么 |
        | --- | --- |
        | ``(tenant, owner, conversation_id, seq)`` | 顺序号重复 |
        | ``(tenant, owner, turn_id, role)`` | **同一轮同一角色只能一条** |

        第二个很关键：一轮里 assistant 只能有一条回答。
        若允许两条，前端渲染会乱，且无法判断哪条是最终结果。
        """
        if role not in MESSAGE_ROLES:
            raise ValidationError(
                message=f"非法 role {role}；允许 {sorted(MESSAGE_ROLES)}",
                reason=ReasonCode.VALIDATION_FAILED,
            )
        if status not in MESSAGE_STATUS:
            raise ValidationError(
                message=f"非法 status {status}；允许 {sorted(MESSAGE_STATUS)}",
                reason=ReasonCode.VALIDATION_FAILED,
            )
        if seq < 1:
            raise ValidationError(
                message="seq 必须 >= 1", reason=ReasonCode.VALIDATION_FAILED
            )
        if content_text is None:
            raise ValidationError(
                message="content_text 不能为 None（空消息请用空串）",
                reason=ReasonCode.VALIDATION_FAILED,
            )

        now = datetime.now(UTC)
        await session.execute(
            text(
                "INSERT INTO conversation_conversation_message ("
                " message_id, tenant_id, workspace_id, library_id,"
                " business_node_id, owner_account_id, conversation_id,"
                " turn_id, seq, role, status, content_text, content_hash,"
                " citations, redacted_at, created_at, updated_at, revision"
                ") VALUES ("
                " :mid, :t, :w, :lib,"
                " :node, :owner, :cid,"
                " :tid, :seq, :role, :st, :ctext, :chash,"
                " CAST(:cites AS JSON), NULL, :now, :now, 1)"
            ),
            {
                "mid": message_id,
                "t": tenant_id,
                "w": workspace_id,
                "lib": library_id,
                "node": business_node_id,
                "owner": owner_account_id,
                "cid": conversation_id,
                "tid": turn_id,
                "seq": int(seq),
                "role": role,
                "st": status,
                "ctext": content_text,
                "chash": _hash32({"text": content_text}),
                "cites": _j(citations or []),
                "now": to_db_naive(now),
            },
        )
        return {
            "message_id": message_id,
            "seq": int(seq),
            "status": status,
            "revision": 1,
        }

    async def redact(
        self, session: AsyncSession, *, tenant_id: str, message_id: str,
        expected_revision: int,
    ) -> None:
        """脱敏消息内容（保留行与 hash 供审计）。

        **不删行**：删了就无法证明「这里原来有内容、何时被脱敏」。
        """
        spec = CasSpec(
            table="conversation_conversation_message",
            scope={"tenant_id": tenant_id, "message_id": message_id},
            assignments={
                "content_text": "[REDACTED]",
                "status": "redacted",
                "redacted_at": to_db_naive(datetime.now(UTC)),
            },
            extra_where=["redacted_at IS NULL"],
        )
        await cas_update(
            session, spec, expected_revision=expected_revision,
            conflict_message="消息已脱敏或已被修改",
        )

    async def list_for_conversation(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        conversation_id: str,
        after_seq: int = 0,
        limit: int = 200,
    ) -> list[dict]:
        """按 ``seq`` 升序取消息（增量拉取用 ``after_seq``）。"""
        rows = (
            await session.execute(
                text(
                    "SELECT message_id, turn_id, seq, role, status,"
                    " content_text, citations, redacted_at, created_at"
                    "  FROM conversation_conversation_message"
                    " WHERE tenant_id = :t AND conversation_id = :c AND seq > :after"
                    " ORDER BY seq LIMIT :lim"
                ),
                {
                    "t": tenant_id, "c": conversation_id,
                    "after": int(after_seq), "lim": int(limit),
                },
            )
        ).mappings().all()
        out = []
        for r in rows:
            d = dict(r)
            d["citations"] = _json_out(d["citations"]) or []
            d["created_at"] = ensure_utc(r["created_at"])
            d["redacted_at"] = (
                ensure_utc(r["redacted_at"]) if r["redacted_at"] else None
            )
            out.append(d)
        return out


# ---------------------------------------------------------------------------
# insight 导入与同步
# ---------------------------------------------------------------------------


