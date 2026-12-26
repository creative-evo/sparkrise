"""B01 consumes the asset Outbox. Commit the snapshot fence before HTTP.

A matching receipt advances confirmed_revision. A lost receipt leaves an
unknown binding for reconciliation, so redelivery cannot repeat the POST.
"""
from __future__ import annotations

from typing import Any

from sqlalchemy import text

from sparkrise.common.observability.logging import get_logger, log_extra
from sparkrise.common.outbox import InboxRepository

log = get_logger("asset.brand_sync_task")

#: 任务名（与 ``runtime/celery_app.EXTRA_TASK_SPECS`` 的键一致）
TASK_NAME = "sr.asset.brand.sync"
CONSUMER_NAME = "asset.brand.sync"
SOURCE_SERVICE = "asset"


async def _load_brand_row(
    session: Any, *, tenant_id: str, library_id: str, brand_id: str
) -> dict[str, Any] | None:
    row = (
        await session.execute(
            text(
                "SELECT b.workspace_id, b.library_id, b.brand_id, b.revision, n.display_name, b.slogan, b.tone_tags, "
                "b.target_audience, b.banned_words, b.brand_colors "
                "FROM asset_brand_profile b "
                "JOIN asset_business_node n ON n.tenant_id = b.tenant_id AND n.node_id = b.brand_id "
                "WHERE b.tenant_id = :t AND b.brand_id = :bid AND b.deleted_at IS NULL "
                "AND n.deleted_at IS NULL AND n.library_id=:lib AND b.library_id=:lib LIMIT 1"
            ),
            {"t": tenant_id, "bid": brand_id, "lib": library_id},
        )
    ).mappings().first()
    return dict(row) if row else None


async def prepare_binding(
    session: Any, *, tenant_id: str, settings: Any, row: dict, sending: bool,
) -> dict | None:
    """Pin the desired snapshot during profile save and fence each external write."""
    namespace = settings.brandvault_namespace_id
    config = settings.brandvault_config_version_id
    brand_id, revision = row["brand_id"], int(row["revision"])
    from datetime import UTC, datetime
    from uuid import uuid4

    from sparkrise.modules.asset.application.brandvault_sync import snapshot_digest

    params = dict(state="unknown" if sending else "pending", t=tenant_id, ns=namespace, cfg=config, b=brand_id, rev=revision,
                  w=row["workspace_id"], lib=row["library_id"], now=datetime.now(UTC),
                  event=f"brand.sync:{brand_id}:{revision}", digest=snapshot_digest(row))
    current = (await session.execute(text(
        "SELECT binding_id,revision,status,desired_revision FROM asset_bv_brand_binding "
        "WHERE tenant_id=:t AND namespace_id=:ns AND brand_id=:b"
    ), params)).mappings().first()
    if current:
        if current["desired_revision"] > revision or (sending and current["status"] in {"unknown", "revoked", "blocked"}):
            return None
        params.update(id=current["binding_id"], old=current["revision"])
        if not sending and current["status"] in {"unknown", "revoked", "blocked"}:
            params["state"] = current["status"]
        result = await session.execute(text(
            "UPDATE asset_bv_brand_binding SET desired_revision=:rev, snapshot_hash=:digest, "
            "config_version_id=:cfg, event_id=:event, status=:state, updated_at=:now, "
            "revision=revision+1 WHERE binding_id=:id AND tenant_id=:t AND revision=:old "
            "AND library_id=:lib AND workspace_id=:w AND bv_brand_id=:b"
        ), params)
        if result.rowcount != 1:
            raise ValueError("品牌绑定版本冲突")
    else:
        params["id"] = uuid4().hex
        await session.execute(text(
            "INSERT INTO asset_bv_brand_binding (binding_id,tenant_id,created_at,updated_at,revision,"
            "workspace_id,library_id,business_node_id,namespace_id,config_version_id,brand_id,"
            "bv_brand_id,desired_revision,event_id,snapshot_hash,status) VALUES "
            "(:id,:t,:now,:now,1,:w,:lib,:b,:ns,:cfg,:b,:b,:rev,:event,:digest,:state)"
        ), params)
    return params


async def stage_brand_sync(session: Any, *, tenant_id: str, library_id: str, brand_id: str) -> None:
    from sparkrise.common.config.settings import get_settings

    settings = get_settings()
    if not (settings.brandvault_namespace_id and settings.brandvault_config_version_id):
        return
    row = await _load_brand_row(session, tenant_id=tenant_id, library_id=library_id, brand_id=brand_id)
    if not row or await prepare_binding(
        session, tenant_id=tenant_id, settings=settings, row=row, sending=False
    ) is None:
        raise ValueError("品牌档案和绑定版本不一致")


async def handle_brand_sync(session: Any, envelope: Any) -> dict[str, Any]:
    """消费一条 ``brand.sync`` 事件：把品牌档案推给 BrandVault（B01）。"""
    from sparkrise.common.config.settings import get_settings
    from sparkrise.common.providers.brandvault import (
        BrandvaultClient,
        brandvault_config_problem,
    )
    from sparkrise.modules.asset.application.brandvault_sync import brand_payload

    payload = envelope.payload or {}
    tenant_id = str(envelope.scope.tenant_id)
    if payload.get("tenant_id", tenant_id) != tenant_id:
        raise ValueError("品牌事件租户不匹配")
    brand_id = str(payload.get("brand_id") or "")
    revision = int(payload.get("revision") or 0)

    if not brand_id:
        return {"status": "skipped", "reason": "missing_brand_id"}

    # 1) Inbox 去重：同一 (brand, revision) 的重复投递只处理一次
    settings = get_settings()
    if brandvault_config_problem(settings) is not None:
        log.info(
            "BrandVault 未配置，跳过品牌同步",
            extra=log_extra(event_name="asset.brand_sync.unconfigured", operation_id=brand_id),
        )
        return {"status": "skipped", "reason": "brandvault_unconfigured"}

    # 3) 读当前品牌档案（事务内读；HTTP 在事务外——见下方说明）
    namespace = getattr(settings, "brandvault_namespace_id", "")
    config = getattr(settings, "brandvault_config_version_id", "")
    if not namespace or not config:
        return {"status": "blocked", "reason": "missing_domain"}
    inbox = InboxRepository("asset")
    receipt = await inbox.begin(
        session,
        event_id=f"brand.sync:{brand_id}:{revision}",
        source_service=SOURCE_SERVICE,
        consumer_name=CONSUMER_NAME,
        payload={"tenant_id": tenant_id, "brand_id": brand_id, "revision": revision},
        tenant_id=tenant_id,
    )
    if not receipt["claimed"]:
        log.info(
            "重复的品牌同步事件（已处理过，跳过）",
            extra=log_extra(event_name="asset.brand_sync.duplicate", operation_id=brand_id),
        )
        return {"status": "duplicate"}

    # 2) BV 是否配置了
    row = await _load_brand_row(
        session, tenant_id=tenant_id, library_id=str(payload.get("library_id") or ""),
        brand_id=brand_id,
    )
    if row is None:
        return {"status": "skipped", "reason": "brand_not_found"}

    if int(row["revision"]) != revision:
        return {"status": "skipped", "reason": "stale_revision"}
    body = brand_payload(row)
    from datetime import UTC, datetime

    params = await prepare_binding(session, tenant_id=tenant_id, settings=settings, row=row, sending=True)
    if params is None:
        return {"status": "blocked", "reason": "binding_unavailable"}
    # 未取得明确回执前，重投不得覆盖远端更新或重发结果未知的请求。
    await session.commit()
    client = BrandvaultClient(settings)
    resp = await client.upsert_brand(body)

    # 4) 200 回包核对：brand_id 必须等于我们发送的别名
    got_id = str(resp.get("brand_id") or "")
    if got_id != brand_id or any(resp.get(k) != value for k, value in body.items()):
        log.warning(
            "品牌同步回包 brand_id 不匹配（结果不得视为已确认）",
            extra=log_extra(
                event_name="asset.brand_sync.mismatch",
                operation_id=brand_id,
                safe_reason="snapshot_mismatch",
            ),
        )
        raise ValueError("BrandVault 确认快照不一致")

    params["now"] = datetime.now(UTC)
    result = await session.execute(text(
        "UPDATE asset_bv_brand_binding SET confirmed_revision=:rev, status='synced', "
        "revision=revision+1, updated_at=:now WHERE binding_id=:id AND tenant_id=:t "
        "AND desired_revision=:rev AND snapshot_hash=:digest AND status='unknown' "
        "AND EXISTS (SELECT 1 FROM asset_brand_profile WHERE tenant_id=:t AND brand_id=:b "
        "AND library_id=:lib AND revision=:rev AND deleted_at IS NULL)"
    ), params)
    if result.rowcount != 1:
        return {"status": "blocked", "reason": "stale_receipt"}
    log.info(
        "品牌已同步到 BrandVault",
        extra=log_extra(event_name="asset.brand_sync.ok", operation_id=brand_id),
    )
    return {"status": "synced", "brand_id": brand_id, "revision": revision}


__all__ = ["TASK_NAME", "handle_brand_sync"]
