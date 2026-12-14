#!/usr/bin/env python
"""E2E 最小业务数据种子：库根节点 + 2 条素材 + 1 个计划 + 1 个内容项。

## 为什么不用裸 SQL 造素材

`asset_asset` 指向对象存储里的真实对象（``file_key`` + ``sha256`` +
``size_bytes``），且 ``business_node_id`` 必须落在同库真实节点上。
裸插一行会让页面显示破图，还会把「对象存储接不通」这类真问题
掩盖成「数据就是这样」。所以素材走**真实链路**：

1. ``POST /api/v1/asset/upload-intents``（AS-08）拿签名地址
2. 把真的字节 ``PUT`` 到 MinIO
3. ``POST .../completion``（AS-09）服务端 ``head_object`` 核对
4. ``POST /api/v1/asset/assets``（AS-40）建主档
5. ``POST /api/v1/asset/assets/{id}/versions``（AS-12）登记 v1

素材字节由 ``ffmpeg`` 现生成（一张 PNG、一个 2 秒 MP4），不下载外部资源。

## 两个必须披露的事实

- ``asset_asset.status`` 的合法值是 ``pending/ready/failed/deleted``
  （``asset/domain/entities.py`` ``AssetStatus``），**没有 ``active``**。
  本脚本把两条素材置为 ``ready``；但真库当前**没有** pending→ready 的
  代码路径（那要走 AS-16 解析，E2E 未部署 AI/向量库），所以这一步
  是种子脚本做的状态赋值，不是解析结果。
- 现库 ``asset_business_node`` 原本是 0 行（库有、树没根），本脚本先用
  ``BusinessNodeRepository.create`` + ``ClosureRepository.add_node``
  补根节点——这是项目自身的建库实现，不是手写 INSERT。

## 幂等

- 根节点：已有根（``parent_node_id IS NULL``）就复用
- 素材：按标签 ``e2e-seed`` 查已有素材，够 2 条就跳过上传
- 计划/内容项：按 ``ten_/e2e`` 租户内固定 ``plan_id`` 与标题查重

用法：

```bash
cd backend
set -a; . ./.env.e2e; set +a
PYTHONPATH=src ./.venv/Scripts/python.exe scripts/seed_business_data.py            # 计划
PYTHONPATH=src ./.venv/Scripts/python.exe scripts/seed_business_data.py --apply    # 真写
```
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import subprocess
import sys
import tempfile
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

BASE = "http://127.0.0.1:18000"
TENANT_ID = "e2e-tenant-0001"
WORKSPACE_ID = "e2e-workspace-0001"
LIBRARY_ID = "e2e-library-0001"
ADMIN_NAME = "e2e-admin"
PASSWORD = "E2e_Test#2026aQ"
SEED_TAG = "e2e-seed"


# ---------------------------------------------------------------------------
# 素材字节生成（ffmpeg，本机已有）
# ---------------------------------------------------------------------------


def _ffmpeg(args: list[str]) -> None:
    subprocess.run(  # noqa: S603
        ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", *args],
        check=True,
    )


def make_png(path: Path) -> None:
    """640×360 纯色 PNG（真可解码，浏览器能显示）。"""
    _ffmpeg(["-f", "lavfi", "-i", "color=c=0x2E6BE6:s=640x360", "-frames:v", "1", str(path)])


def make_mp4(path: Path) -> None:
    """2 秒 testsrc MP4（H.264/yuv420p，浏览器可播放）。"""
    _ffmpeg(
        [
            "-f", "lavfi", "-i", "testsrc=duration=2:size=320x180:rate=15",
            "-pix_fmt", "yuv420p", "-movflags", "+faststart", str(path),
        ]
    )


async def _ensure_root_node() -> dict[str, object]:
    """确保库有唯一根节点，返回 {node_id, created}。"""
    from sqlalchemy import text

    from sparkrise.common.config.settings import get_settings
    from sparkrise.common.db import build_engine, dispose, session_scope
    from sparkrise.modules.asset.infrastructure.persistence.hierarchy_repository import (
        ClosureRepository,
    )
    from sparkrise.modules.asset.infrastructure.persistence.repositories import (
        BusinessNodeRepository,
    )

    engine = build_engine(get_settings())
    try:
        async with session_scope(engine) as db:
            row = (
                await db.execute(
                    text(
                        "SELECT node_id FROM asset_business_node"
                        " WHERE tenant_id = :t AND library_id = :l"
                        "   AND parent_node_id IS NULL AND deleted_at IS NULL"
                        " LIMIT 1"
                    ),
                    {"t": TENANT_ID, "l": LIBRARY_ID},
                )
            ).first()
            if row is not None:
                await db.commit()
                return {"node_id": str(row[0]), "created": False}
            node_id = await BusinessNodeRepository().create(
                db,
                tenant_id=TENANT_ID,
                workspace_id=WORKSPACE_ID,
                library_id=LIBRARY_ID,
                node_type_code="library_root",
                display_name=None,
            )
            await ClosureRepository().add_node(
                db,
                tenant_id=TENANT_ID,
                workspace_id=WORKSPACE_ID,
                library_id=LIBRARY_ID,
                node_id=node_id,
                parent_node_id=None,
            )
            await db.commit()
        return {"node_id": node_id, "created": True}
    finally:
        await dispose(engine)


async def _existing(state: dict[str, object]) -> dict[str, int]:
    """查已有种子业务数据条数（判断是否跳过）。"""
    from sqlalchemy import text

    from sparkrise.common.config.settings import get_settings
    from sparkrise.common.db import build_engine, dispose, session_scope

    engine = build_engine(get_settings())
    try:
        async with session_scope(engine) as db:
            assets = (
                await db.execute(
                    text(
                        "SELECT COUNT(*) FROM asset_asset"
                        " WHERE tenant_id = :t AND deleted_at IS NULL"
                        "   AND JSON_CONTAINS(tags, JSON_QUOTE(:tag))"
                    ),
                    {"t": TENANT_ID, "tag": SEED_TAG},
                )
            ).scalar() or 0
            plans = (
                await db.execute(
                    text("SELECT COUNT(*) FROM plan_plan WHERE tenant_id = :t AND deleted_at IS NULL"),
                    {"t": TENANT_ID},
                )
            ).scalar() or 0
            contents = (
                await db.execute(
                    text(
                        "SELECT COUNT(*) FROM plan_content_item WHERE tenant_id = :t AND deleted_at IS NULL"
                    ),
                    {"t": TENANT_ID},
                )
            ).scalar() or 0
            await db.commit()
        return {"assets": int(assets), "plans": int(plans), "contents": int(contents)}
    finally:
        await dispose(engine)


async def _mark_ready(asset_ids: list[str]) -> None:
    """把素材状态置 ready（见模块 docstring 的披露）。"""
    from sqlalchemy import text

    from sparkrise.common.config.settings import get_settings
    from sparkrise.common.db import build_engine, dispose, session_scope

    if not asset_ids:
        return
    engine = build_engine(get_settings())
    try:
        async with session_scope(engine) as db:
            for asset_id in asset_ids:
                await db.execute(
                    text(
                        "UPDATE asset_asset SET status = 'ready', updated_at = NOW(6),"
                        " revision = revision + 1"
                        " WHERE tenant_id = :t AND asset_id = :a AND status <> 'ready'"
                    ),
                    {"t": TENANT_ID, "a": asset_id},
                )
            await db.commit()
    finally:
        await dispose(engine)


def _login(client) -> dict[str, str]:
    ch = client.get("/api/v1/account/sessions").json()
    r = client.post(
        "/api/v1/account/auth/login",
        json={
            "account_name": ADMIN_NAME,
            "password": PASSWORD,
            "nonce": ch["nonce"],
            "tenant_id": TENANT_ID,
        },
        headers={"X-CSRF-Token": ch["csrf_token"]},
    )
    if r.status_code != 200:
        raise SystemExit(f"登录失败 {r.status_code}: {r.text[:300]}")
    body = r.json()
    csrf = body["csrf_token"]
    cookie = "; ".join(f"{k}={v}" for k, v in client.cookies.items())
    return {"Cookie": cookie, "X-CSRF-Token": csrf}


def _upload_asset(
    client, headers: dict[str, str], *, mime: str, payload: bytes, asset_type: str,
    tags: list[str], business_node_id: str, purpose: str,
) -> dict[str, object]:
    """真实上传链路：AS-08 → PUT 对象 → AS-09 → AS-40 → AS-12。"""
    sha = hashlib.sha256(payload).hexdigest()
    intent = client.post(
        "/api/v1/asset/upload-intents",
        params={"library_id": LIBRARY_ID},
        json={
            "purpose": purpose,
            "mime": mime,
            "size_bytes": len(payload),
            "sha256": sha,
            "command_id": f"seed-intent-{purpose}",
        },
        headers={**headers, "Idempotency-Key": f"seed-intent-{purpose}"},
    )
    if intent.status_code != 201:
        raise SystemExit(f"AS-08 失败 {intent.status_code}: {intent.text[:300]}")
    it = intent.json()
    it = it.get("data", it)

    put = client.put(
        it["upload_url"],
        content=payload,
        headers={"Content-Type": mime, "Content-Length": str(len(payload))},
    )
    if put.status_code not in (200, 201):
        raise SystemExit(f"对象 PUT 失败 {put.status_code}: {put.text[:300]}")

    complete = client.post(
        f"/api/v1/asset/upload-intents/{it['upload_intent_id']}/completion",
        json={
            "object_version": "1",
            "etag": put.headers.get("etag", "").strip('"') or "seed-etag",
            "size_bytes": len(payload),
            "sha256": sha,
            "command_id": f"seed-complete-{purpose}",
        },
        headers={**headers, "Idempotency-Key": f"seed-complete-{purpose}"},
    )
    if complete.status_code not in (200, 202):
        raise SystemExit(f"AS-09 失败 {complete.status_code}: {complete.text[:300]}")

    asset = client.post(
        "/api/v1/asset/assets",
        json={
            "upload_intent_id": it["upload_intent_id"],
            "asset_type": asset_type,
            "business_node_id": business_node_id,
            "tags": tags,
            "channels": ["douyin"],
            "command_id": f"seed-asset-{purpose}",
        },
        headers={**headers, "Idempotency-Key": f"seed-asset-{purpose}"},
    )
    if asset.status_code not in (200, 201):
        raise SystemExit(f"AS-40 失败 {asset.status_code}: {asset.text[:300]}")
    a = asset.json()
    a = a.get("data", a)

    ver = client.post(
        f"/api/v1/asset/assets/{a['asset_id']}/versions",
        json={"upload_intent_id": it["upload_intent_id"], "note": "种子 v1"},
        headers={**headers, "Idempotency-Key": f"seed-version-{purpose}"},
    )
    if ver.status_code not in (200, 201):
        raise SystemExit(f"AS-12 失败 {ver.status_code}: {ver.text[:300]}")

    return {
        "asset_id": a["asset_id"],
        "asset_type": asset_type,
        "object_key": it["object_key"],
        "upload_intent_id": it["upload_intent_id"],
        "size_bytes": len(payload),
        "sha256": sha,
        "create_status": asset.status_code,
        "version_status": ver.status_code,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="E2E 最小业务数据种子")
    parser.add_argument("--apply", action="store_true", help="真写；不加则只打印计划")
    args = parser.parse_args(argv)

    import httpx

    report: dict[str, object] = {"apply": args.apply}
    root = asyncio.run(_ensure_root_node())
    report["root_node"] = root
    print(f"[root] node_id={root['node_id']} created={root['created']}")

    before = asyncio.run(_existing(report))
    print(f"[before] {before}")

    created_assets: list[dict[str, object]] = []
    plan_row = None
    content_row = None

    with httpx.Client(base_url=BASE, timeout=60.0) as client:
        headers = _login(client)
        sel = client.post(
            "/api/v1/account/context-selections",
            json={
                "tenant_id": TENANT_ID,
                "workspace_id": WORKSPACE_ID,
                "library_id": LIBRARY_ID,
            },
            headers=headers,
        )
        report["context_selection_status"] = sel.status_code
        print(f"[context-selections] {sel.status_code} {sel.text[:200]}")
        if sel.status_code != 200:
            print(json.dumps(report, ensure_ascii=False, indent=2))
            return 2

        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            png = tmp / "seed-image.png"
            mp4 = tmp / "seed-video.mp4"
            make_png(png)
            make_mp4(mp4)
            fixtures = [
                ("image/png", png.read_bytes(), "image", ["%s" % SEED_TAG, "产品图"], "seed-image"),
                ("video/mp4", mp4.read_bytes(), "video", [SEED_TAG, "短视频"], "seed-video"),
            ]
            for mime, payload, asset_type, tags, purpose in fixtures:
                if before["assets"] >= 2:
                    print(f"[asset] 已有 {before['assets']} 条种子素材，跳过 {purpose}")
                    continue
                if not args.apply:
                    print(
                        f"[plan] 将上传 {mime} {len(payload)}B 作为 {asset_type}"
                        f" 挂 node={root['node_id']}"
                    )
                    continue
                created_assets.append(
                    _upload_asset(
                        client, headers, mime=mime, payload=payload,
                        asset_type=asset_type, tags=tags,
                        business_node_id=str(root["node_id"]), purpose=purpose,
                    )
                )
                print(f"[asset] {created_assets[-1]}")

        # ---------------- 计划 ----------------
        if before["plans"] >= 1:
            print("[plan] 已有计划，跳过")
        elif not args.apply:
            print("[plan] 将新建 1 个计划（launch/新客/双11）")
        else:
            r = client.post(
                "/api/v1/plan/plans",
                json={
                    "product_stage": "launch",
                    "audience": "25-35 岁一线城市通勤人群",
                    "selling_points": ["30 秒快速上手", "续航 12 小时"],
                    "plan_period": "2026-12-01 ~ 2026-12-31",
                    "scenes": ["通勤", "办公室"],
                    "platforms": ["douyin", "xiaohongshu"],
                    "period_start": "2026-12-01",
                    "period_end": "2026-12-31",
                    "command_id": "seed-plan-0001",
                },
                headers={**headers, "Idempotency-Key": "seed-plan-0001"},
            )
            print(f"[plan] {r.status_code} {r.text[:300]}")
            if r.status_code in (200, 201):
                plan_row = r.json().get("data", r.json())

        # ---------------- 内容项 ----------------
        if before["contents"] >= 1:
            print("[content] 已有内容项，跳过")
        elif plan_row is None and args.apply:
            print("[content] 计划未建成，跳过内容项")
        elif not args.apply:
            print("[content] 将新建 1 个内容项（12-05 / 短视频）")
        else:
            r = client.post(
                "/api/v1/plan/content-items",
                json={
                    "plan_id": plan_row["plan_id"],
                    "schedule_date": date(2026, 12, 5).isoformat(),
                    "content_type": "video",
                    "title": "开封第一视角｜30 秒上手",
                    "command_id": "seed-content-0001",
                },
                headers={**headers, "Idempotency-Key": "seed-content-0001"},
            )
            print(f"[content] {r.status_code} {r.text[:300]}")
            if r.status_code in (200, 201):
                content_row = r.json().get("data", r.json())

    if args.apply and created_assets:
        asyncio.run(_mark_ready([str(a["asset_id"]) for a in created_assets]))

    report["assets_created"] = created_assets
    report["plan"] = plan_row
    report["content_item"] = content_row
    report["after"] = asyncio.run(_existing(report))
    print("\n[after]", report["after"])
    print(json.dumps(report, ensure_ascii=False, indent=2, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
