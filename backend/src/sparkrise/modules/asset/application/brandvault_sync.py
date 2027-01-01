"""Resolve tenant-scoped asset inputs for B02 and validate the current B01 snapshot.

A remote acceptance is not completion. Only the registered parse task polls B03.
"""
from __future__ import annotations

import json
import os
import re
from datetime import date, datetime
from typing import Any

from sqlalchemy import text

from sparkrise.common.observability.logging import get_logger, log_extra

log = get_logger("asset.brandvault_sync")

_HEX_COLOR = re.compile(r"^#[0-9a-fA-F]{6}$")


def asset_uid_for(sha256: bytes | str) -> str:
    hexd = sha256.hex() if isinstance(sha256, bytes | bytearray) else str(sha256).lower()
    return "ast_" + hexd[:32]


def sha_range_for(asset_uid: str) -> tuple[bytes, bytes] | None:
    """``ast_<32 hex>`` → sha256 二进制列的 [下界, 上界]（前缀范围扫描，走索引）。"""
    m = re.fullmatch(r"ast_([0-9a-f]{32})", asset_uid or "")
    if not m:
        return None
    prefix = bytes.fromhex(m.group(1))
    return prefix + b"\x00" * 16, prefix + b"\xff" * 16


def _json(raw: Any, default: Any) -> Any:
    if raw is None:
        return default
    if isinstance(raw, bytes | bytearray):
        raw = raw.decode("utf-8")
    if isinstance(raw, str):
        try:
            return json.loads(raw)
        except ValueError:
            return default
    return raw


def _day(v: Any) -> str | None:
    if v is None:
        return None
    if isinstance(v, datetime | date):
        return v.strftime("%Y-%m-%d")
    s = str(v)
    return s[:10] if re.match(r"^\d{4}-\d{2}-\d{2}", s) else None


def brand_payload(row: dict[str, Any]) -> dict[str, Any]:
    """品牌档案行 → brandvault ``/ai/brands`` 请求体。"""
    banned = _json(row.get("banned_words"), [])
    words: list[str] = []
    if isinstance(banned, dict):
        for k in ("zh", "en"):
            words += [str(w) for w in banned.get(k) or [] if str(w).strip()]
    elif isinstance(banned, list):
        words = [str(w) for w in banned if str(w).strip()]
    colors: list[str] = []
    for c in _json(row.get("brand_colors"), []) or []:
        candidates = [c] if isinstance(c, str) else list(c.values()) if isinstance(c, dict) else []
        for v in candidates:
            if isinstance(v, str) and _HEX_COLOR.match(v.strip()):
                colors.append(v.strip().lower())
                break
    tone = [str(t) for t in (_json(row.get("tone_tags"), []) or []) if isinstance(t, str | int)]
    return {
        "brand_id": str(row["brand_id"]),
        "name": str(row.get("display_name") or row["brand_id"])[:256],
        "slogan": str(row.get("slogan") or "")[:512],
        "tone_tags": tone[:50],
        "audience": str(row.get("target_audience") or "")[:512],
        "banned_words": sorted(set(words))[:500],
        "palette_hex": list(dict.fromkeys(colors))[:20],
    }


#: 视为「已确认可用」的状态值（见模块 docstring 的枚举不一致说明）
LICENSE_OK = frozenset({"valid"})
RIGHTS_OK = frozenset({"valid"})


def license_payload(row: dict[str, Any] | None) -> dict[str, Any] | None:
    """许可行 → brandvault ``license``；不是已确认可用一律不传（brandvault 会挡住检索与出片）。"""
    if not row or str(row.get("status") or "") not in LICENSE_OK:
        return None
    channels = [str(c) for c in (_json(row.get("channels"), []) or []) if str(c).strip()]
    out: dict[str, Any] = {
        "license_id": str(row["license_id"]),
        "scope": "commercial" if int(row.get("commercial") or 0) else "internal",
        "channels": channels,
    }
    if _day(row.get("valid_from")):
        out["valid_from"] = _day(row.get("valid_from"))
    if _day(row.get("valid_until")):
        out["valid_until"] = _day(row.get("valid_until"))
    return out


def asset_rights_license(asset: dict[str, Any] | None) -> dict[str, Any] | None:
    """没有许可行时，用素材主档的权利投影；``rights_status`` 不是已确认可用就不传。"""
    if not asset or str(asset.get("rights_status") or "") not in RIGHTS_OK:
        return None
    out: dict[str, Any] = {
        "license_id": f"asset-rights-{asset['asset_id']}",
        "scope": "commercial" if int(asset.get("commercial") or 0) else "internal",
        "channels": [str(c) for c in (_json(asset.get("channels"), []) or []) if str(c).strip()],
    }
    if _day(asset.get("auth_expire")):
        out["valid_until"] = _day(asset.get("auth_expire"))
    return out


def effective_license(lic_row: dict[str, Any] | None, asset: dict[str, Any] | None) -> dict[str, Any] | None:
    """许可行优先；**有许可行但不可用**（撤销 / 过期 / 待定）就是不可用，不回落到主档。"""
    if lic_row:
        return license_payload(lic_row)
    return asset_rights_license(asset)


def license_equivalent(a: dict[str, Any] | None, b: dict[str, Any] | None) -> bool:
    """比较两份许可的语义内容，忽略 brandvault 归一化追加的空字段。

    brandvault 存储许可时会补齐 ``valid_from`` / ``valid_until`` / ``note`` 空字段，
    而本端 ``license_payload`` / ``asset_rights_license`` 只在有值时带日期字段，直接 ``==``
    会因这些空字段误判为不一致；此处只按语义内容（含空值等价）比对。
    """

    def _norm(d: dict[str, Any] | None) -> Any:
        if not isinstance(d, dict):
            return d
        return {k: v for k, v in d.items() if v not in (None, "", [])}

    return _norm(a) == _norm(b)


def ingest_object_key(*, tenant_id: str, asset_id: str, version_id: str, source_key: str) -> str:
    """brandvault 侧的存放位置：按租户 / 素材 / 版本唯一，扩展名沿用源对象（决定素材类型）。"""
    ext = os.path.splitext(source_key)[1].lower()
    ext = ext if re.fullmatch(r"\.[a-z0-9]{1,10}", ext) else ""
    safe = [re.sub(r"[^A-Za-z0-9_-]", "_", x)[:64] for x in (tenant_id, asset_id, version_id)]
    return f"sr/{safe[0]}/{safe[1]}/{safe[2]}{ext}"


def snapshot_digest(row: dict[str, Any]) -> bytes:
    import hashlib
    import json

    return hashlib.sha256(json.dumps(
        brand_payload(row), ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode()).digest()


async def load_sync_inputs(session: Any, *, tenant_id: str, asset_version_id: str) -> dict[str, Any] | None:
    """读同步所需的全部本模块数据；版本不存在返回 None。"""
    v = (await session.execute(text(
        "SELECT version_id, asset_id, workspace_id, library_id, business_node_id, sha256, file_key, mime, object_id "
        "FROM asset_asset_version WHERE tenant_id = :t AND version_id = :v"),
        {"t": tenant_id, "v": asset_version_id})).mappings().first()
    if v is None:
        return None
    v = dict(v)
    from sparkrise.modules.asset.infrastructure.persistence.repositories import ObjectManifestRepository

    repo = ObjectManifestRepository()
    manifest = await repo.get(session, tenant_id=tenant_id, object_id=v["object_id"])
    if (not manifest or manifest["status"] != "active" or manifest["owner_service"] != "asset"
            or manifest["bucket_alias"] != "asset" or manifest["purpose"] != "asset"
            or manifest["library_id"] != v["library_id"] or manifest["workspace_id"] != v["workspace_id"]
            or manifest["business_node_id"] not in (None, v["business_node_id"])
            or manifest["sha256"] != v["sha256"] or manifest["object_key"] != v["file_key"]):
        manifest = None
    location = await repo.location(session, manifest=manifest) if manifest else None
    asset = (await session.execute(text(
        "SELECT asset_id, tags, commercial, channels, auth_expire, rights_status "
        "FROM asset_asset WHERE tenant_id = :t AND asset_id = :a AND deleted_at IS NULL "
        "AND library_id=:l AND business_node_id=:n"),
        {"t": tenant_id, "a": v["asset_id"], "l": v["library_id"], "n": v["business_node_id"]})).mappings().first()
    lic = (await session.execute(text(
        "SELECT license_id, commercial, valid_from, valid_until, channels, status "
        "FROM asset_asset_license WHERE tenant_id = :t AND asset_version_id = :v "
        "ORDER BY license_version DESC LIMIT 1"),
        {"t": tenant_id, "v": asset_version_id})).mappings().first()
    brand = (await session.execute(text(
        "SELECT b.brand_id, b.revision, b.workspace_id, b.library_id, n.display_name, b.slogan, b.tone_tags, b.target_audience, b.banned_words, "
        "b.brand_colors FROM asset_business_node_closure c "
        "JOIN asset_brand_profile b ON b.tenant_id = c.tenant_id AND b.brand_id = c.ancestor_node_id "
        "JOIN asset_business_node n ON n.tenant_id = c.tenant_id AND n.node_id = c.ancestor_node_id "
        "WHERE c.tenant_id = :t AND c.library_id = :l AND c.descendant_node_id = :n "
        "AND b.library_id=:l AND n.library_id=:l AND b.deleted_at IS NULL AND n.deleted_at IS NULL ORDER BY c.depth ASC LIMIT 1"),
        {"t": tenant_id, "l": v["library_id"], "n": v["business_node_id"]})).mappings().first()
    return {"version": v, "location": location, "manifest": dict(manifest) if manifest else None,
            "tags": _json((asset or {}).get("tags"), []) if asset else [],
            "asset": dict(asset) if asset else None,
            "license": dict(lic) if lic else None, "brand": dict(brand) if brand else None}


async def confirmed_binding(session: Any, *, inputs: dict, tenant_id: str, namespace: str, config: str):
    v, brand = inputs["version"], inputs["brand"]
    binding = (await session.execute(text(
        "SELECT binding_id FROM asset_bv_brand_binding WHERE tenant_id=:t AND library_id=:l "
        "AND workspace_id=:w AND namespace_id=:ns AND config_version_id=:cfg AND brand_id=:b "
        "AND bv_brand_id=:b AND business_node_id=:b AND desired_revision=:rev "
        "AND confirmed_revision=:rev AND status='synced' AND snapshot_hash=:digest"
    ), dict(t=tenant_id, l=v["library_id"], w=brand["workspace_id"], ns=namespace,
            cfg=config, b=brand["brand_id"], rev=brand["revision"], digest=snapshot_digest(brand))
    )).mappings().first()
    return binding


async def sync_version(session: Any, *, client: Any, storage: Any, tenant_id: str, asset_version_id: str,
                       ttl_seconds: int, namespace: str = "", config: str = "", before_submit: Any = None, settings: Any = None) -> dict[str, Any]:
    """把一个素材版本交给 brandvault。返回写进 ``degrade`` 的摘要（不含 URL / 密钥）。"""
    inputs = await load_sync_inputs(session, tenant_id=tenant_id, asset_version_id=asset_version_id)
    if inputs is None:
        return {"brandvault": "skipped:version_missing"}
    if inputs["brand"] is None:
        # 素材不在任何有品牌档案的节点下：brandvault 按品牌隔离，没有品牌就无处安放
        return {"brandvault": "skipped:no_brand_profile"}
    if inputs["manifest"] is None:
        return {"brandvault": "skipped:object_missing"}
    v, m = inputs["version"], inputs["manifest"]
    from datetime import UTC, datetime

    brand = inputs["brand"]
    binding = await confirmed_binding(session, inputs=inputs, tenant_id=tenant_id,
                                      namespace=namespace, config=config)
    if not namespace or not config or not binding:
        return {"brandvault": "waiting_brand"}
    lic = effective_license(inputs["license"], inputs["asset"]) if inputs["asset"] else None
    today = datetime.now(UTC).date().isoformat()
    if (not lic or lic.get("scope") != "commercial"
            or (lic.get("valid_from") or "") > today or (lic.get("valid_until") or "9999") < today):
        return {"brandvault": "blocked_license"}
    if settings is not None:
        from sparkrise.modules.asset.application.object_location import select_storage

        storage = select_storage(settings, m["bucket_alias"], inputs["location"], default=storage)
    url = await storage.presign_get_internal(bucket=str(m["bucket_alias"]), object_key=str(m["object_key"]),
                                             ttl_seconds=ttl_seconds)
    sha = v["sha256"]
    body: dict[str, Any] = {
        "brand_id": str(inputs["brand"]["brand_id"]),
        "object_key": ingest_object_key(tenant_id=tenant_id, asset_id=str(v["asset_id"]),
                                        version_id=str(v["version_id"]), source_key=str(m["object_key"])),
        "sha256": sha.hex() if isinstance(sha, bytes | bytearray) else str(sha).lower(),
        "source_url": url.url,
        "tags_manual": [str(t) for t in (inputs["tags"] or []) if isinstance(t, str | int)][:50],
    }
    if v.get("mime"):
        body["mime"] = str(v["mime"])
    body["license"] = lic
    if before_submit is not None:
        await before_submit()
    accepted = await client.ingest(body)
    task_id = accepted.get("task_id")
    if (not isinstance(task_id, str) or not task_id or len(task_id) > 255
            or task_id.strip() != task_id or accepted.get("asset_uid") != asset_uid_for(sha)):
        return {"brandvault": "invalid_receipt", "brandvault_status": "unknown"}
    log.info("素材已交给 brandvault", extra=log_extra(
        event_name="asset.brandvault.ingested", operation_id=asset_version_id,
        safe_reason=f"licensed={bool(lic)}"))
    return {"brandvault": "accepted", "brandvault_task_id": accepted.get("task_id"),
            "brandvault_asset_uid": accepted["asset_uid"], "brandvault_licensed": True,
            "brandvault_namespace": namespace, "brandvault_config": config,
            "brandvault_binding": binding["binding_id"], "brandvault_revision": brand["revision"]}


async def brand_for_node(session: Any, *, tenant_id: str, library_id: str, node_id: str) -> str | None:
    """节点（含自身）最近的、带品牌档案且未删除的祖先；不属于本租户 / 本库返回 None。"""
    row = (await session.execute(text(
        "SELECT b.brand_id FROM asset_business_node_closure c "
        "JOIN asset_brand_profile b ON b.tenant_id = c.tenant_id AND b.brand_id = c.ancestor_node_id "
        "JOIN asset_business_node n ON n.tenant_id = c.tenant_id AND n.node_id = c.ancestor_node_id "
        "WHERE c.tenant_id = :t AND c.library_id = :l AND c.descendant_node_id = :n "
        "AND b.deleted_at IS NULL AND n.deleted_at IS NULL ORDER BY c.depth ASC LIMIT 1"),
        {"t": tenant_id, "l": library_id, "n": node_id})).mappings().first()
    return str(row["brand_id"]) if row else None


async def map_hits_to_versions(session: Any, *, tenant_id: str, library_id: str, brand_id: str,
                               asset_uids: list[str]) -> dict[str, list[dict[str, Any]]]:
    """brandvault ``asset_uid`` → 本租户 / 本库 / 该品牌子树内、未删除素材的版本（**一条查询**）。

    同前缀多版本**全部返回**、不猜最新（数据字典约定）；查不到的 uid 不出现在结果里
    （素材已删除、或属于别的库 / 品牌）。
    """
    ranges = {uid: rng for uid in dict.fromkeys(asset_uids) if (rng := sha_range_for(uid)) is not None}
    if not ranges:
        return {}
    params: dict[str, Any] = {"t": tenant_id, "l": library_id, "b": brand_id}
    conds = []
    for i, (lo, hi) in enumerate(ranges.values()):
        params[f"lo{i}"], params[f"hi{i}"] = lo, hi
        conds.append(f"(v.sha256 >= :lo{i} AND v.sha256 <= :hi{i})")
    rows = (await session.execute(text(
        "SELECT v.version_id, v.asset_id, v.sha256 FROM asset_asset_version v "
        "JOIN asset_asset a ON a.tenant_id = v.tenant_id AND a.asset_id = v.asset_id "
        "JOIN asset_business_node_closure c ON c.tenant_id = v.tenant_id AND c.library_id = v.library_id "
        "AND c.descendant_node_id = v.business_node_id "
        "WHERE v.tenant_id = :t AND v.library_id = :l AND c.ancestor_node_id = :b "
        "AND a.deleted_at IS NULL AND (" + " OR ".join(conds) + ") ORDER BY v.version_id"),
        params)).mappings().all()
    out: dict[str, list[dict[str, Any]]] = {}
    for r in rows:
        uid = asset_uid_for(r["sha256"])
        if uid in ranges:
            out.setdefault(uid, []).append({"version_id": r["version_id"], "asset_id": r["asset_id"]})
    return out


async def resolve_render_media(session: Any, *, tenant_id: str, library_id: str | None,
                               business_node_id: str | None, asset_ids: list[str]) -> dict[str, Any]:
    """出片用的品牌与素材 UID，**全部由服务端按租户解析**（不信客户端给的品牌 / sha256）。

    - 有素材：每个 ``asset_id`` 必须属于本租户且未删除，取其当前版本 sha256 与所属品牌；
      所有素材必须同属一个品牌；
    - 没素材：品牌取任务所属业务节点最近的品牌祖先。
    """
    from sparkrise.common.contracts.errors import ReasonCode, ValidationError

    uids: list[str] = []
    brands: set[str] = set()
    for asset_id in dict.fromkeys(a for a in asset_ids if a):
        row = (await session.execute(text(
            "SELECT a.library_id, a.business_node_id, v.sha256 FROM asset_asset a "
            "JOIN asset_asset_version v ON v.tenant_id = a.tenant_id AND v.version_id = a.current_version_id "
            "WHERE a.tenant_id = :t AND a.asset_id = :a AND a.deleted_at IS NULL"),
            {"t": tenant_id, "a": asset_id})).mappings().first()
        if row is None:
            raise ValidationError(message=f"素材 {asset_id} 不存在或已删除", reason=ReasonCode.VALIDATION_FAILED,
                                  http_status=422)
        brand = await brand_for_node(session, tenant_id=tenant_id, library_id=str(row["library_id"]),
                                     node_id=str(row["business_node_id"]))
        if brand is None:
            raise ValidationError(message=f"素材 {asset_id} 不在任何品牌下，无法用于出片",
                                  reason=ReasonCode.VALIDATION_FAILED, http_status=422)
        brands.add(brand)
        uids.append(asset_uid_for(row["sha256"]))
    if not uids:
        if not (library_id and business_node_id):
            raise ValidationError(message="无法确定品牌：请选择素材，或在品牌下的项目中发起生成",
                                  reason=ReasonCode.VALIDATION_FAILED, http_status=422)
        brand = await brand_for_node(session, tenant_id=tenant_id, library_id=library_id,
                                     node_id=business_node_id)
        if brand is None:
            raise ValidationError(message="当前项目不在任何品牌下，无法出片", reason=ReasonCode.VALIDATION_FAILED,
                                  http_status=422)
        brands.add(brand)
    if len(brands) != 1:
        raise ValidationError(message="所选素材分属不同品牌，不能混剪到同一条成片",
                              reason=ReasonCode.VALIDATION_FAILED, http_status=422)
    return {"brand_id": brands.pop(), "asset_uids": list(dict.fromkeys(uids))}


async def unusable_timeline_assets(session: Any, *, tenant_id: str, asset_uids: list[str],
                                   today: str) -> list[str]:
    """成片里用到的素材，在**本系统**里是否仍存在且许可可用；返回不合格的 uid。

    brandvault 只知道同步那一刻的许可；之后在本系统撤销许可 / 删除素材，它并不知道。
    所以结算前在这里按本系统的现状再核一遍（无授权素材 0 条进成片）。
    """
    bad: list[str] = []
    for uid in dict.fromkeys(asset_uids):
        rng = sha_range_for(uid)
        if rng is None:
            bad.append(uid)
            continue
        rows = (await session.execute(text(
            "SELECT a.asset_id, a.commercial, a.channels, a.auth_expire, a.rights_status, v.version_id "
            "FROM asset_asset_version v JOIN asset_asset a ON a.tenant_id = v.tenant_id "
            "AND a.asset_id = v.asset_id WHERE v.tenant_id = :t AND a.deleted_at IS NULL "
            "AND v.sha256 >= :lo AND v.sha256 <= :hi"),
            {"t": tenant_id, "lo": rng[0], "hi": rng[1]})).mappings().all()
        ok = False
        for r in rows:
            lic_row = (await session.execute(text(
                "SELECT license_id, commercial, valid_from, valid_until, channels, status "
                "FROM asset_asset_license WHERE tenant_id = :t AND asset_version_id = :v "
                "ORDER BY license_version DESC LIMIT 1"),
                {"t": tenant_id, "v": r["version_id"]})).mappings().first()
            lic = effective_license(dict(lic_row) if lic_row else None, dict(r))
            if lic and lic["scope"] == "commercial" and (lic.get("valid_until") or "9999-12-31") >= today \
                    and (lic.get("valid_from") or "0000-01-01") <= today:
                ok = True
                break
        if not ok:
            bad.append(uid)
    return bad


async def resolve_bv_brand_id(session: Any, *, tenant_id: str, brand_id: str) -> str | None:
    """SR 品牌节点 → 当前配置命名空间下最新的 BrandVault 远端 ``bv_brand_id``。

    未同步 / 无绑定返回 ``None``（调用方决定报错文案）；SQL 属资产域。
    """
    from sparkrise.common.config.settings import get_settings

    settings = get_settings()
    namespace = str(getattr(settings, "brandvault_namespace_id", "") or "")
    row = (await session.execute(text(
        "SELECT bv_brand_id FROM asset_bv_brand_binding "
        "WHERE tenant_id = :t AND brand_id = :b "
        "AND (:ns = '' OR namespace_id = :ns) "
        "ORDER BY revision DESC LIMIT 1"
    ), {"t": tenant_id, "b": brand_id, "ns": namespace})).mappings().first()
    if not row or not row.get("bv_brand_id"):
        return None
    return str(row["bv_brand_id"])


async def asset_tag_rows(session: Any, *, tenant_id: str, asset_ids: list[str]) -> list[dict[str, Any]]:
    """按 ``asset_id`` 取 ``tags`` 与 ``created_at``（AS-15 本地候选范围过滤用）。

    SQL 留在资产域内（路由层不写裸 SQL）；调用方负责把 ``tags`` 的 JSON 文本/列表归一。
    """
    ids = [str(a) for a in dict.fromkeys(asset_ids) if a]
    if not ids:
        return []
    placeholders = ", ".join(f":aid{i}" for i in range(len(ids)))
    params: dict[str, Any] = {"t": tenant_id}
    for i, aid in enumerate(ids):
        params[f"aid{i}"] = aid
    rows = (await session.execute(text(
        "SELECT asset_id, tags, created_at FROM asset_asset "
        f"WHERE tenant_id = :t AND asset_id IN ({placeholders})"
    ), params)).mappings().all()
    return [dict(r) for r in rows]


__all__ = ["asset_rights_license", "asset_tag_rows", "resolve_bv_brand_id", "asset_uid_for", "brand_for_node", "brand_payload", "effective_license",
           "license_equivalent", "resolve_render_media", "unusable_timeline_assets", "ingest_object_key",
           "license_payload", "load_sync_inputs", "map_hits_to_versions", "sha_range_for", "sync_version"]
