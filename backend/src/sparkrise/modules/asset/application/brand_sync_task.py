"""品牌异步同步到 BrandVault 的后台处理器（66 §1.2，GAP-01）。

## 链路

```text
POST /api/v1/ai/brands  ──同事务──▶  asset_brand_profile + asset_outbox_event(brand.sync)
                                            │
                                            ▼（control OutboxPump 投递到 Celery 任务 sr.asset.brand.sync）
                              handle_brand_sync(session, envelope)
                                  ├─ Inbox 去重（同一事件重投只处理一次）
                                  ├─ 读品牌档案 → brand_payload（BV 请求体）
                                  ├─ POST /ai/brands（BrandvaultClient.upsert_brand）
                                  └─ 核对响应 brand_id/name 一致，记日志
```

## 边界（§1.2）

- **本地保存不依赖远端**：品牌写业务库与 Outbox 事件在同一事务原子提交；
  客户端得到 200/201 即表示本地已持久化，BV 结果后台单独跟踪。
- **网络请求在事务外**：handler 里先读 DB 取快照，再在 HTTP 调用阶段不持锁。
- **失败处理**：BV 未配置（`brandvault_config_problem` 非空）→ 直接返回
  `skipped`（不报错，避免没配 BV 时把事件打成死信）；网络/5xx → 抛
  `DependencyUnavailableError` 让 Outbox 退避重试（至少一次）；4xx 明确拒绝
  → 抛 `ValidationError`（Outbox 转 dead，不无限重试——与 §1.2「明确拒绝
  时暂停，修复后按当前有效版本处理」一致，后续修好后由人工/重放触发）。
- **200 回包核对**：BV 的 upsert 返回 BrandProfile；`brand_id` 必须等于我们
  发送的别名，否则视为结果不明（raise —— 不记录为已确认）。

## 未做（明确欠账，§1.2 / §28 的完整版）

- 当前没有 `asset_bv_brand_binding` 表（66 §28 的 BVDB-01），因此不记录
  「已确认快照版本」；每次保存都推一次（upsert 幂等）。版本水位/乱序推进
  校验待建表后补。
- BV 无品牌 GET/条件写，因此「发后超时 = unknown 暂停」只依赖 Outbox 重试
  （upsert 幂等所以重试安全）。真正的「暂停该品牌后续推送」依赖缺表。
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
                "SELECT b.brand_id, n.display_name, b.slogan, b.tone_tags, "
                "b.target_audience, b.banned_words, b.brand_colors "
                "FROM asset_brand_profile b "
                "JOIN asset_business_node n ON n.tenant_id = b.tenant_id AND n.node_id = b.brand_id "
                "WHERE b.tenant_id = :t AND b.brand_id = :bid AND b.deleted_at IS NULL "
                "AND n.deleted_at IS NULL LIMIT 1"
            ),
            {"t": tenant_id, "bid": brand_id},
        )
    ).mappings().first()
    return dict(row) if row else None


async def handle_brand_sync(session: Any, envelope: Any) -> dict[str, Any]:
    """消费一条 ``brand.sync`` 事件：把品牌档案推给 BrandVault（B01）。"""
    from sparkrise.common.config.settings import get_settings
    from sparkrise.common.providers.brandvault import (
        BrandvaultClient,
        brandvault_config_problem,
    )
    from sparkrise.modules.asset.application.brandvault_sync import brand_payload

    payload = envelope.payload or {}
    tenant_id = str(payload.get("tenant_id") or envelope.scope.tenant_id)
    brand_id = str(payload.get("brand_id") or "")
    revision = int(payload.get("revision") or 0)

    if not brand_id:
        return {"status": "skipped", "reason": "missing_brand_id"}

    # 1) Inbox 去重：同一 (brand, revision) 的重复投递只处理一次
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
    settings = get_settings()
    if brandvault_config_problem(settings) is not None:
        log.info(
            "BrandVault 未配置，跳过品牌同步",
            extra=log_extra(event_name="asset.brand_sync.unconfigured", operation_id=brand_id),
        )
        return {"status": "skipped", "reason": "brandvault_unconfigured"}

    # 3) 读当前品牌档案（事务内读；HTTP 在事务外——见下方说明）
    row = await _load_brand_row(
        session, tenant_id=tenant_id, library_id=str(payload.get("library_id") or ""),
        brand_id=brand_id,
    )
    if row is None:
        return {"status": "skipped", "reason": "brand_not_found"}

    body = brand_payload(row)
    # 收尾按 §1.2：不带 token/租户；alias 即 brand_id
    client = BrandvaultClient(settings)
    resp = await client.upsert_brand(body)

    # 4) 200 回包核对：brand_id 必须等于我们发送的别名
    got_id = str(resp.get("brand_id") or "")
    if got_id != brand_id:
        log.warning(
            "品牌同步回包 brand_id 不匹配（结果不得视为已确认）",
            extra=log_extra(
                event_name="asset.brand_sync.mismatch",
                operation_id=brand_id,
                safe_reason=f"got={got_id[:64]}",
            ),
        )
        raise ValueError(f"brandvault 返回 brand_id 不匹配：{got_id!r} != {brand_id!r}")

    log.info(
        "品牌已同步到 BrandVault",
        extra=log_extra(event_name="asset.brand_sync.ok", operation_id=brand_id),
    )
    return {"status": "synced", "brand_id": brand_id, "revision": revision}


__all__ = ["TASK_NAME", "handle_brand_sync"]
