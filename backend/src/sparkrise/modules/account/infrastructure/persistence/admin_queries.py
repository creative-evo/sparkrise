"""console realm 的只读查询（**本模块表 + 只读 SQL**）。

## 为什么单独一层

客户域的仓储都是「按已核验租户取自己的东西」。管理端要的是**跨租户分页**，
查询形状完全不同（平台范围、按状态过滤、审计动作白名单），
硬塞进 ``billing_repositories`` 会让两种调用互相污染授权假设。

这里只做两件事：

1. **只读 SELECT**，不写任何表（写一律走 account 的仓储/操作流）
2. 每页多取一行（``limit + 1``）判断有无下一页，**不查 total**
   （`03` §2「不把当前页长度当总数」）

## 行过滤必须先下推

`27` §14.4：「先有权行谓词后 keyset，不能取一页后删行伪 total」。
所以审计/操作的可见范围作为 SQL 条件传入，不在 Python 里过滤。
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from sqlalchemy import bindparam, text

from sparkrise.common.contracts.errors import NotFoundError
from sparkrise.common.db import ensure_utc, to_db_naive
from sparkrise.common.ops import compute_scope_key

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

Row = dict[str, Any]


def _after_clause(
    after: tuple[datetime, str] | None, *, id_col: str
) -> tuple[str, dict[str, Any]]:
    """keyset 条件 + 参数（``(created_at, id) < (:t, :i)``）。"""
    if after is None:
        return "", {}
    return (
        f" AND (created_at < :after_t OR (created_at = :after_t AND {id_col} < :after_i))",
        {"after_t": after[0], "after_i": after[1]},
    )


# ---------------------------------------------------------------------------
# MG-04 operators
# ---------------------------------------------------------------------------


async def page_operators(
    session: AsyncSession, *, limit: int, after: tuple[datetime, str] | None,
) -> list[Row]:
    """平台工作人员**最小摘要**：不出 issuer/subject/IdP token。

    `revision`（行乐观锁版本）**必须带上**：`operator.set_roles` 的
    `expected_revision` 是必填（`admin_catalog.py:263-274`、`31:700`），
    而 `31:269` 的 `OperatorSummary` 字段清单里本来就写了 `revision`。
    缺它 → 前端拿不到 CAS 版本 → 只能手填或拿 `permission_version` 顶替，
    两者都是猜（`UE-mg04-01`）。
    """
    where, params = _after_clause(after, id_col="operator_id")
    rows = (
        await session.execute(
            text(
                "SELECT operator_id, display_name, role_codes, status,"
                " permission_version, revision, last_login_at, created_at"
                "  FROM account_platform_operator"
                " WHERE 1 = 1" + where +
                " ORDER BY created_at DESC, operator_id DESC LIMIT :lim"
            ),
            {**params, "lim": limit + 1},
        )
    ).mappings().all()
    out: list[Row] = []
    for r in rows:
        d = dict(r)
        d["role_codes"] = _json_list(d.get("role_codes"))
        d["created_at"] = ensure_utc(d["created_at"])
        d["last_login_at"] = ensure_utc(d.get("last_login_at"))
        out.append(d)
    return out


# ---------------------------------------------------------------------------
# MG-05 tenants
# ---------------------------------------------------------------------------


async def page_tenants(
    session: AsyncSession,
    *,
    status: str | None,
    limit: int,
    after: tuple[datetime, str] | None,
) -> list[Row]:
    """租户**运行/开通摘要**：不出客户正文、不出成员/账单。"""
    where, params = _after_clause(after, id_col="tenant_id")
    extra = ""
    if status:
        extra = " AND status = :st"
        params["st"] = status
    rows = (
        await session.execute(
            text(
                "SELECT tenant_id, name, status, settings_version,"
                " revision, created_at, updated_at"
                "  FROM account_tenant"
                " WHERE 1 = 1" + extra + where +
                " ORDER BY created_at DESC, tenant_id DESC LIMIT :lim"
            ),
            {**params, "lim": limit + 1},
        )
    ).mappings().all()
    return [
        {**dict(r), "created_at": ensure_utc(r["created_at"]),
         "updated_at": ensure_utc(r["updated_at"])}
        for r in rows
    ]


# ---------------------------------------------------------------------------
# MG-06 policy versions
# ---------------------------------------------------------------------------


async def page_policy_versions(
    session: AsyncSession,
    *,
    policy_keys: tuple[str, ...],
    limit: int,
    after: tuple[datetime, str] | None,
    scope_key: str | None = None,
) -> list[Row]:
    """策略版本列表。**只读已收权配置**，草稿/激活走 MG-09/11。"""
    where, params = _after_clause(after, id_col="policy_id")
    params["keys"] = list(policy_keys)
    scope_sql = ""
    if scope_key:
        scope_sql = " AND scope_key = :sk"
        params["sk"] = scope_key
    stmt = text(
        "SELECT policy_id, policy_key, scope_key, catalog_scope,"
        " version_no, schema_version, status, activated_at,"
        " created_at, revision"
        "  FROM account_business_policy"
        " WHERE policy_key IN :keys" + scope_sql + where +
        " ORDER BY created_at DESC, policy_id DESC LIMIT :lim"
    ).bindparams(bindparam("keys", expanding=True))
    rows = (
        await session.execute(stmt, {**params, "lim": limit + 1})
    ).mappings().all()
    return [
        {
            **dict(r),
            "activated_at": ensure_utc(r.get("activated_at")),
            "created_at": ensure_utc(r["created_at"]),
        }
        for r in rows
    ]


# ---------------------------------------------------------------------------
# MG-07 audit events
# ---------------------------------------------------------------------------


async def page_audit_events(
    session: AsyncSession,
    *,
    team_actions: frozenset[str],
    self_actions: frozenset[str],
    operator_id: str,
    limit: int,
    after: tuple[datetime, str] | None,
    from_ts: datetime,
    to_ts: datetime,
    target_tenant_id: str | None = None,
    action: str | None = None,
    decision: str | None = None,
    trace_id: str | None = None,
) -> list[Row]:
    """安全审计**最小脱敏投影**。

    ``27`` §14.4：A/R 看全部已注册动作；O/F 只看职责域 + **本人**安全事件，
    且行过滤在 SQL（否则 total/分页会假）。
    """
    params: dict[str, Any] = {
        "from_ts": from_ts,
        "to_ts": to_ts,
        "self_actions": list(self_actions),
        "op": operator_id,
    }
    where = (
        " WHERE occurred_at >= :from_ts AND occurred_at < :to_ts"
        " AND (action IN :team_actions"
        "      OR (action IN :self_actions AND actor_id = :op))"
    )
    params["team_actions"] = list(team_actions)

    if target_tenant_id:
        where += " AND tenant_id = :tid"
        params["tid"] = target_tenant_id
    if action:
        where += " AND action = :action"
        params["action"] = action
    if decision:
        where += " AND decision = :decision"
        params["decision"] = decision
    if trace_id:
        where += " AND trace_id = :trace"
        params["trace"] = trace_id

    after_sql, after_params = _after_clause(after, id_col="audit_event_id")
    params.update(after_params)

    stmt = text(
        "SELECT audit_event_id, tenant_id, service_code, action,"
        " decision, reason_code, trace_id, occurred_at, safe_metadata"
        "  FROM account_security_audit" + where + after_sql +
        " ORDER BY occurred_at DESC, audit_event_id DESC LIMIT :lim"
    ).bindparams(
        bindparam("team_actions", expanding=True),
        bindparam("self_actions", expanding=True),
    )
    rows = (
        await session.execute(stmt, {**params, "lim": limit + 1})
    ).mappings().all()

    out: list[Row] = []
    for r in rows:
        meta = _json_dict(r.get("safe_metadata"))
        out.append(
            {
                "audit_event_id": r["audit_event_id"],
                "time": ensure_utc(r["occurred_at"]),
                "owner": r["service_code"],
                "action": r["action"],
                "decision": r["decision"],
                "safe_code": r["reason_code"],
                "trace_id": r["trace_id"],
                "target_tenant_id": r["tenant_id"],
                # operation_id 只从白名单 metadata 取（31 §18.3）
                "operation_id": meta.get("admin_operation_id"),
            }
        )
    return out


# ---------------------------------------------------------------------------
# MG-08 points ledger / MG-19 orders / MG-20 cash
# ---------------------------------------------------------------------------


async def page_billing_records(
    session: AsyncSession,
    *,
    tenant_id: str,
    points_account_id: str,
    limit: int,
    after: tuple[datetime, str] | None,
) -> list[Row]:
    where, params = _after_clause(after, id_col="bill_id")
    rows = (
        await session.execute(
            text(
                "SELECT bill_id, points_account_id, operation, change_points,"
                " balance_after, owner_service, reservation_id, origin_bill_id,"
                " refund_kind, created_at"
                "  FROM account_billing_record"
                " WHERE tenant_id = :t AND points_account_id = :p" + where +
                " ORDER BY created_at DESC, bill_id DESC LIMIT :lim"
            ),
            {**params, "t": tenant_id, "p": points_account_id, "lim": limit + 1},
        )
    ).mappings().all()
    return [{**dict(r), "created_at": ensure_utc(r["created_at"])} for r in rows]


async def fetch_points_account(
    session: AsyncSession, *, tenant_id: str, points_account_id: str
) -> Row | None:
    row = (
        await session.execute(
            text(
                "SELECT points_account_id, tenant_id, workspace_id, scope_kind,"
                " total_points, reserved_points, revision, updated_at"
                "  FROM account_points_account"
                " WHERE tenant_id = :t AND points_account_id = :p"
            ),
            {"t": tenant_id, "p": points_account_id},
        )
    ).mappings().first()
    return dict(row) if row else None


async def page_recharge_orders(
    session: AsyncSession,
    *,
    limit: int,
    after: tuple[datetime, str] | None,
    tenant_id: str | None = None,
    status: str | None = None,
) -> list[Row]:
    """财务订单最小投影（`31` §20.1）。**不含凭证原文/客户身份。**"""
    where, params = _after_clause(after, id_col="order_id")
    if tenant_id:
        where += " AND tenant_id = :t"
        params["t"] = tenant_id
    if status:
        where += " AND status = :st"
        params["st"] = status
    rows = (
        await session.execute(
            text(
                "SELECT order_id, tenant_id, points_account_id, offer_id,"
                " pricing_policy_id, points, cash_amount, currency, status,"
                " expires_at, paid_at, refund_entry_id, revision, created_at"
                "  FROM account_recharge_order"
                " WHERE 1 = 1" + where +
                " ORDER BY created_at DESC, order_id DESC LIMIT :lim"
            ),
            {**params, "lim": limit + 1},
        )
    ).mappings().all()
    return [
        {
            **dict(r),
            "expires_at": ensure_utc(r["expires_at"]),
            "paid_at": ensure_utc(r.get("paid_at")),
            "created_at": ensure_utc(r["created_at"]),
        }
        for r in rows
    ]


async def page_cash_entries(
    session: AsyncSession,
    *,
    limit: int,
    after: tuple[datetime, str] | None,
    tenant_id: str | None = None,
    order_id: str | None = None,
    kind: str | None = None,
) -> list[Row]:
    """现金账**不可变最小投影**。证据只给状态，不给原 hash/URL。"""
    where, params = _after_clause(after, id_col="entry_id")
    if tenant_id:
        where += " AND tenant_id = :t"
        params["t"] = tenant_id
    if order_id:
        where += " AND order_id = :o"
        params["o"] = order_id
    if kind:
        where += " AND kind = :k"
        params["k"] = kind
    rows = (
        await session.execute(
            text(
                "SELECT entry_id, tenant_id, order_id, kind, amount, currency,"
                " occurred_at, confirmed_at, origin_entry_id, billing_record_id,"
                " admin_operation_id, created_at"
                "  FROM account_cash_entry"
                " WHERE 1 = 1" + where +
                " ORDER BY created_at DESC, entry_id DESC LIMIT :lim"
            ),
            {**params, "lim": limit + 1},
        )
    ).mappings().all()
    return [
        {
            **dict(r),
            "occurred_at": ensure_utc(r["occurred_at"]),
            "confirmed_at": ensure_utc(r["confirmed_at"]),
            "created_at": ensure_utc(r["created_at"]),
        }
        for r in rows
    ]


# ---------------------------------------------------------------------------
# MG-09/10 operations
# ---------------------------------------------------------------------------


async def page_operations(
    session: AsyncSession,
    *,
    limit: int,
    after: tuple[datetime, str] | None,
    view: str,
    operator_id: str,
    role_actions: tuple[str, ...],
    status: str | None = None,
    action_key: str | None = None,
    target_tenant_id: str | None = None,
) -> list[Row]:
    """``view=mine`` / ``approvable`` / ``visible`` 的**行级范围下推**。

    ``approvable`` 还要求「当前岗位对该 action 有审批资格」——这个集合
    由目录算出（``role_actions``），不能在取页后再过滤。
    """
    where = " WHERE 1 = 1"
    params: dict[str, Any] = {"op": operator_id}

    if view == "mine":
        where += " AND requester_operator_id = :op"
    elif view == "approvable":
        where += (
            " AND status = 'pending_approval'"
            " AND requester_operator_id <> :op"
            " AND expires_at > :now"
            " AND action_key IN :acts"
        )
        params["acts"] = list(role_actions) or [""]
        params["now"] = datetime.now(UTC).replace(tzinfo=None)
    else:  # visible：本人申请 + 本人审批（不冒充审计全量）
        where += (
            " AND (requester_operator_id = :op OR approver_operator_id = :op)"
        )

    if status:
        where += " AND status = :st"
        params["st"] = status
    if action_key:
        where += " AND action_key = :ak"
        params["ak"] = action_key
    if target_tenant_id:
        where += " AND target_tenant_id = :tid"
        params["tid"] = target_tenant_id

    after_sql, after_params = _after_clause(after, id_col="operation_id")
    params.update(after_params)

    stmt = text(
        "SELECT operation_id, action_key, target_tenant_id,"
        " target_service, target_resource_type, target_resource_id,"
        " requester_operator_id, approver_operator_id, status,"
        " approval_required, request_body, expires_at, approved_at,"
        " executed_at, result_summary, error_code, revision, created_at"
        "  FROM account_admin_operation" + where + after_sql +
        " ORDER BY created_at DESC, operation_id DESC LIMIT :lim"
    )
    if view == "approvable":
        stmt = stmt.bindparams(bindparam("acts", expanding=True))
    rows = (
        await session.execute(stmt, {**params, "lim": limit + 1})
    ).mappings().all()
    return [_operation_row(r) for r in rows]


async def fetch_operation(
    session: AsyncSession, *, operation_id: str
) -> Row | None:
    row = (
        await session.execute(
            text(
                "SELECT operation_id, action_key, target_tenant_id,"
                " target_service, target_resource_type, target_resource_id,"
                " requester_operator_id, approver_operator_id, status,"
                " approval_required, request_body, expires_at, approved_at,"
                " executed_at, result_summary, error_code, revision, created_at"
                "  FROM account_admin_operation WHERE operation_id = :o"
            ),
            {"o": operation_id},
        )
    ).mappings().first()
    return _operation_row(row) if row else None


def _operation_row(r: Any) -> Row:
    d = dict(r)
    d["request_body"] = _json_dict(d.get("request_body"))
    d["result_summary"] = _json_dict(d.get("result_summary"))
    for k in ("expires_at", "approved_at", "executed_at", "created_at"):
        d[k] = ensure_utc(d.get(k))
    return d


# ---------------------------------------------------------------------------
# MG-13 runtime summary
# ---------------------------------------------------------------------------


async def runtime_counts(session: AsyncSession) -> dict[str, Any]:
    """只读安全摘要：**不返回任意 SQL 结果、内部 URL、原文或密钥**。

    取的都是账户自己已注册的运维表（alert/dead_letter/operation），
    按类别计数，不暴露具体 payload。
    """
    alerts = (
        await session.execute(
            text(
                "SELECT severity, COUNT(*) AS n FROM account_alert_record"
                " WHERE status <> 'resolved' GROUP BY severity"
            )
        )
    ).mappings().all()
    dead = (
        await session.execute(
            text(
                "SELECT COUNT(*) AS n FROM account_dead_letter"
                " WHERE status = 'pending'"
            )
        )
    ).scalar_one()
    ops = (
        await session.execute(
            text(
                "SELECT status, COUNT(*) AS n FROM account_admin_operation"
                " GROUP BY status"
            )
        )
    ).mappings().all()
    expiring = (
        await session.execute(
            text(
                "SELECT COUNT(*) AS n FROM account_admin_operation"
                " WHERE status IN ('pending_approval', 'approved')"
                "   AND expires_at <= :soon"
            ),
            {"soon": datetime.now(UTC).replace(tzinfo=None)},
        )
    ).scalar_one()
    return {
        "alerts_by_severity": {str(r["severity"]): int(r["n"]) for r in alerts},
        "dead_letters_pending": int(dead),
        "operations_by_status": {str(r["status"]): int(r["n"]) for r in ops},
        "operations_expired_unreconciled": int(expiring),
    }


async def runtime_guard_state(session: AsyncSession) -> dict[str, Any] | None:
    """读 CFG-031（account.runtime_guard）当前生效版本的安全摘要。"""
    row = (
        await session.execute(
            text(
                "SELECT v.version_no, v.status, v.document, v.created_at"
                "  FROM account_configuration_binding b"
                "  JOIN account_configuration_version v"
                "    ON v.config_version_id = b.active_version_id"
                " WHERE b.owner_code = 'account'"
                "   AND b.config_key = 'account.runtime_guard'"
                "   AND b.scope_key = 'platform'"
            )
        )
    ).mappings().first()
    if not row:
        return None
    doc = _json_dict(row["document"])
    return {
        "version_no": int(row["version_no"]),
        "status": str(row["status"]),
        "pause_new_work": bool(doc.get("pause_new_work", False)),
        "pause_new_external_effects": bool(
            doc.get("pause_new_external_effects", False)
        ),
        "blocked_action_count": len(doc.get("blocked_actions") or []),
        "activated_at": ensure_utc(row["created_at"]),
    }


# ---------------------------------------------------------------------------
# MG-14/15/16/17/18 配置
# ---------------------------------------------------------------------------


async def fetch_binding(
    session: AsyncSession,
    *,
    owner_code: str,
    config_key: str,
    scope_key: str,
) -> Row | None:
    row = (
        await session.execute(
            text(
                "SELECT binding_id, active_version_id, next_version_no, revision,"
                " activated_at, source_operation_id"
                "  FROM account_configuration_binding"
                " WHERE owner_code = :oc AND config_key = :ck AND scope_key = :sk"
            ),
            {"oc": owner_code, "ck": config_key, "sk": scope_key},
        )
    ).mappings().first()
    if not row:
        return None
    d = dict(row)
    d["activated_at"] = ensure_utc(d.get("activated_at"))
    return d


async def fetch_version(
    session: AsyncSession, *, config_version_id: str
) -> Row | None:
    row = (
        await session.execute(
            text(
                "SELECT config_version_id, owner_code, config_key, scope_kind,"
                " tenant_id, workspace_id, library_id, business_node_id,"
                " version_no, schema_version, document, document_hash, status,"
                " created_by_actor_type, created_by_actor_id, source_operation_id,"
                " sealed_at, created_at, revision"
                "  FROM account_configuration_version"
                " WHERE config_version_id = :v"
            ),
            {"v": config_version_id},
        )
    ).mappings().first()
    if not row:
        return None
    d = dict(row)
    d["document"] = _json_dict(d.get("document"))
    for k in ("sealed_at", "created_at"):
        d[k] = ensure_utc(d.get(k))
    return d


async def page_config_versions(
    session: AsyncSession,
    *,
    owner_code: str,
    config_key: str,
    scope_key: str,
    limit: int,
    after: tuple[datetime, str] | None,
) -> list[Row]:
    where, params = _after_clause(after, id_col="config_version_id")
    rows = (
        await session.execute(
            text(
                "SELECT config_version_id, version_no, schema_version, status,"
                " created_by_actor_type, created_by_actor_id, source_operation_id,"
                " sealed_at, created_at, revision"
                "  FROM account_configuration_version"
                " WHERE owner_code = :oc AND config_key = :ck AND scope_key = :sk"
                + where +
                " ORDER BY created_at DESC, config_version_id DESC LIMIT :lim"
            ),
            {**params, "oc": owner_code, "ck": config_key, "sk": scope_key,
             "lim": limit + 1},
        )
    ).mappings().all()
    return [
        {**dict(r), "sealed_at": ensure_utc(r.get("sealed_at")),
         "created_at": ensure_utc(r["created_at"])}
        for r in rows
    ]


async def page_policy_changes(
    session: AsyncSession,
    *,
    policy_key: str,
    scope_key: str,
    limit: int,
    after: tuple[datetime, str] | None,
) -> list[Row]:
    """business_policy 原生版本链（CFG-001~003 的变更历史）。"""
    where, params = _after_clause(after, id_col="policy_id")
    rows = (
        await session.execute(
            text(
                "SELECT policy_id, version_no, schema_version, status,"
                " activated_at, created_at, revision"
                "  FROM account_business_policy"
                " WHERE policy_key = :pk AND scope_key = :sk" + where +
                " ORDER BY created_at DESC, policy_id DESC LIMIT :lim"
            ),
            {**params, "pk": policy_key, "sk": scope_key, "lim": limit + 1},
        )
    ).mappings().all()
    return [
        {**dict(r), "activated_at": ensure_utc(r.get("activated_at")),
         "created_at": ensure_utc(r["created_at"])}
        for r in rows
    ]


async def fetch_policy(
    session: AsyncSession, *, policy_id: str
) -> Row | None:
    row = (
        await session.execute(
            text(
                "SELECT policy_id, policy_key, scope_key, catalog_scope,"
                " version_no, schema_version, policy_body, status, activated_at,"
                " created_at, revision"
                "  FROM account_business_policy WHERE policy_id = :p"
            ),
            {"p": policy_id},
        )
    ).mappings().first()
    if not row:
        return None
    d = dict(row)
    d["policy_body"] = _json_dict(d.get("policy_body"))
    d["activated_at"] = ensure_utc(d.get("activated_at"))
    d["created_at"] = ensure_utc(d["created_at"])
    return d


async def fetch_active_policy(
    session: AsyncSession, *, policy_key: str, scope_key: str
) -> Row | None:
    row = (
        await session.execute(
            text(
                "SELECT policy_id, version_no, policy_body, schema_version,"
                " activated_at, revision"
                "  FROM account_business_policy"
                " WHERE policy_key = :pk AND scope_key = :sk AND status = 'active'"
                " LIMIT 1"
            ),
            {"pk": policy_key, "sk": scope_key},
        )
    ).mappings().first()
    if not row:
        return None
    d = dict(row)
    d["policy_body"] = _json_dict(d.get("policy_body"))
    d["activated_at"] = ensure_utc(d.get("activated_at"))
    return d


def scope_key_for(
    scope_kind: str,
    *,
    tenant_id: str | None = None,
    workspace_id: str | None = None,
    library_id: str | None = None,
    business_node_id: str | None = None,
) -> str:
    """配置 scope → ``scope_key``（与 DDL 生成列逐字一致）。

    business_policy 的目录词汇不同：``platform`` 映射 ``platform``、
    ``tenant`` 映射 ``tenant:<id>``（`27` §14.5 scope 映射补充）。
    """
    return compute_scope_key(
        scope_kind,
        tenant_id=tenant_id,
        workspace_id=workspace_id,
        library_id=library_id,
        business_node_id=business_node_id,
    )


async def seal_config_version(
    session: AsyncSession,
    *,
    owner_code: str,
    config_key: str,
    scope_key: str,
    expected_revision: int,
    operation_id: str | None = None,
) -> dict:
    """把最新的 draft 版本封版（``draft → sealed``）。

    `27` §14.5：``config.seal_draft``「不自动切 binding」——封版只是
    让版本不可再改，生效仍要 ``config.publish``（双人审批）。
    这里用 CAS 而不是「先读再写」：两个运营同时封同一版本时，
    第二个必须拿到 409 而不是静默覆盖。
    """
    from sparkrise.common.db_cas import CasSpec, cas_update

    row = (
        await session.execute(
            text(
                "SELECT config_version_id, version_no, revision"
                "  FROM account_configuration_version"
                " WHERE owner_code = :oc AND config_key = :ck AND scope_key = :sk"
                "   AND status = 'draft'"
                " ORDER BY version_no DESC LIMIT 1"
            ),
            {"oc": owner_code, "ck": config_key, "sk": scope_key},
        )
    ).mappings().first()
    if row is None:
        raise NotFoundError(message="没有可封版的草稿版本")

    spec = CasSpec(
        table="account_configuration_version",
        scope={"config_version_id": row["config_version_id"]},
        assignments={
            "status": "sealed",
            "sealed_at": to_db_naive(datetime.now(UTC)),
            "source_operation_id": operation_id,
        },
        extra_where=["status = 'draft'"],
    )
    await cas_update(
        session,
        spec,
        expected_revision=int(expected_revision or row["revision"]),
        conflict_message="草稿已被修改，请重新预览",
    )
    return {
        "config_version_id": str(row["config_version_id"]),
        "version_no": int(row["version_no"]),
        "status": "sealed",
    }


# ---------------------------------------------------------------------------
# JSON 列的容错解码
# ---------------------------------------------------------------------------


def _json_dict(raw: Any) -> dict[str, Any]:
    if raw is None:
        return {}
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, (bytes, bytearray)):
        raw = raw.decode("utf-8", "replace")
    if isinstance(raw, str):
        import json

        try:
            out = json.loads(raw)
        except Exception:  # noqa: BLE001
            return {}
        return out if isinstance(out, dict) else {}
    return {}


def _json_list(raw: Any) -> list[str]:
    if raw is None:
        return []
    if isinstance(raw, list):
        return [str(x) for x in raw]
    if isinstance(raw, (bytes, bytearray)):
        raw = raw.decode("utf-8", "replace")
    if isinstance(raw, str):
        import json

        try:
            out = json.loads(raw)
        except Exception:  # noqa: BLE001
            return []
        return [str(x) for x in out] if isinstance(out, list) else []
    return []
