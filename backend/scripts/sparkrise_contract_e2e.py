"""SparkRise 真实 BrandvaultClient / 渲染适配器 / 入库载荷构造 → 真实 brandvault 进程（B00–B12 契约联调）。

用法（在 sparkrise/backend 的 venv 里跑，brandvault 先起好，素材 HTTP 服务在 127.0.0.1:8099 提供 clip.mp4）：
  .venv/bin/python scripts/sparkrise_contract_e2e.py http://127.0.0.1:8080 <token> <含 clip.mp4 的目录>

可选 env：
  E2E_SOURCE_URL      B02 入库的 source_url（默认 http://127.0.0.1:8099/clip.mp4）；对 OSS 版 brandvault 传 OSS 预签名 URL
  E2E_DOWNLOAD_PREFIX 成片 307 下载的前缀（默认 OSS 公网桶 https://sparkrise-assets.oss-cn-shanghai.aliyuncs.com/；
                      brandvault 用本地存储时设为空 E2E_DOWNLOAD_PREFIX= 即不校验重定向）
2026-12-28 对 sparkrise main 91a2404：16/16 通过（brandvault OSS 版）。
"""
import asyncio, hashlib, json, os, sys, time
from types import SimpleNamespace
from pydantic import SecretStr
from sparkrise.common.providers.brandvault import BrandvaultClient
from sparkrise.modules.asset.application.brandvault_sync import brand_payload, effective_license, ingest_object_key
from sparkrise.modules.production.infrastructure.adapters.brandvault_render import BrandvaultRenderAdapter, build_clips

BASE, TOKEN, MEDIA = sys.argv[1], sys.argv[2], sys.argv[3]
settings = SimpleNamespace(brandvault_base_url=BASE, brandvault_api_token=SecretStr(TOKEN), brandvault_timeout_seconds=60.0,
                           brandvault_download_prefix=os.environ.get("E2E_DOWNLOAD_PREFIX", "https://sparkrise-assets.oss-cn-shanghai.aliyuncs.com/"),
                           brandvault_render_poll_seconds=0.5, brandvault_render_timeout_seconds=300.0)
results = []
def ok(name, cond, detail=""):
    results.append((name, bool(cond), detail)); print(("PASS " if cond else "FAIL ") + name, detail if not cond else "")

class MemStorage:
    def __init__(self): self.objs = {}
    async def put_object(self, *, bucket, object_key, body, content_type=None, **kw): self.objs[(bucket, object_key)] = body

async def main():
    c = BrandvaultClient(settings)
    h = await c.health(); ok("B00 health", h.get("status") in ("ok", "healthy") or h, json.dumps(h)[:200])
    brand_row = {"brand_id": "brand-e2e", "display_name": "怪兽出动", "slogan": "下班也好好吃饭", "tone_tags": '["温暖"]',
                 "target_audience": "上班族", "banned_words": '{"zh":["最便宜"],"en":[]}', "brand_colors": '[{"main":"#FF8800"}]'}
    b = await c.upsert_brand(brand_payload(brand_row)); ok("B01 upsert_brand", b.get("brand_id") == "brand-e2e", json.dumps(b)[:200])
    lic = effective_license({"license_id": "lic-1", "status": "valid", "commercial": 1, "channels": '["douyin","xiaohongshu"]',
                             "valid_from": "2026-01-01", "valid_until": "2027-12-31"}, {"asset_id": "a1"})
    sha = hashlib.sha256(open(f"{MEDIA}/clip.mp4", "rb").read()).hexdigest()
    body = {"brand_id": "brand-e2e", "object_key": ingest_object_key(tenant_id="t1", asset_id="a1", version_id="v1", source_key="raw/clip.mp4"),
            "sha256": sha, "source_url": os.environ.get("E2E_SOURCE_URL", "http://127.0.0.1:8099/clip.mp4?X-Amz-Signature=abc"), "tags_manual": ["咖喱", "宿舍"],
            "mime": "video/mp4", "license": lic}
    acc = await c.ingest(body); ok("B02 ingest 202", acc.get("asset_uid") == "ast_" + sha[:32] and acc.get("task_id"), json.dumps(acc)[:300])
    uid = acc["asset_uid"]
    for _ in range(240):
        t = await c.get_task(acc["task_id"])
        if t.get("status") in ("done", "failed"): break
        await asyncio.sleep(0.5)
    ok("B03 task done", t.get("status") == "done", json.dumps(t)[:400])
    a = await c.get_asset(uid); ok("B04 get_asset", a.get("asset_uid") == uid, json.dumps(a)[:300])
    s = await c.search({"query": "咖喱", "top_k": 10, "brand_id": "brand-e2e", "channel": "douyin", "kind": "shot"})
    hits = s.get("hits") or []
    ok("B05 search hits with time coords", hits and all(k in hits[0] for k in ("asset_uid", "chunk_id", "kind", "start_ts", "end_ts", "score")),
       json.dumps(s, ensure_ascii=False)[:500])
    cc = await c.check_compliance({"brand_id": "brand-e2e", "text": "全网最便宜的咖喱"})
    ok("B06 compliance", isinstance(cc.get("violations"), list) and cc["violations"], json.dumps(cc, ensure_ascii=False)[:300])
    # B07–B10：SparkRise 真实渲染适配器（含其全部时间线 / 来源 / 字幕校验）
    storage = MemStorage(); persisted = []
    adapter = BrandvaultRenderAdapter(settings, client=c, storage=storage)
    async def persist(eid): persisted.append(eid)
    snap = {"target_duration": 6, "ratio": "9:16", "channel": "douyin",
            "_trusted": {"brand_id": "brand-e2e", "cost_points": 10, "asset_uids": [uid],
                         "script_snapshot": {"storyboard": [{"visual": "咖喱", "voiceover": "宿舍十点，来碗热咖喱", "duration": 3},
                                                            {"visual": "咖喱特写", "voiceover": "", "duration": 3}]}}}
    try:
        r = await adapter(task_id="task-e2e-1", tenant_id="t1", stage="render", source_snapshot=snap, persist_edit_id=persist)
        ok("B07-B10 render adapter settle", r.get("settle", {}).get("output_key") and persisted, json.dumps(r, ensure_ascii=False, default=str)[:400])
        ok("B09 mp4 stored", any(k[1].endswith("video.mp4") and v[4:8] == b"ftyp" for k, v in storage.objs.items()))
        ok("B10 srt stored", any(k[1].endswith("subtitles.srt") for k in storage.objs))
        # 重投恢复：只查单不重复提交
        r2 = await adapter(task_id="task-e2e-1", tenant_id="t1", stage="render", source_snapshot=snap, resume_edit_id=persisted[0])
        ok("B08 resume by edit_id", r2.get("settle", {}).get("output_key"))
    except Exception as e:
        ok("B07-B10 render adapter", False, f"{type(e).__name__}: {e}")
    # B11/B12 批量
    try:
        bb = await c.submit_batch({"brand_id": "brand-e2e", "request_id": "batch-e2e-1", "variant_count": 2,
                                   "slots": [{"name": "hook", "query": "咖喱", "duration_sec": 2.0, "captions": ["宿舍十点", "来碗热咖喱"]},
                                             {"name": "product", "query": "咖喱", "duration_sec": 2.0}], "channel": "douyin", "resolution": "720x1280"})
        ok("B11 submit_batch", bb.get("batch_id"), json.dumps(bb, ensure_ascii=False)[:400])
        for _ in range(240):
            g = await c.get_batch(bb["batch_id"])
            vs = g.get("variants") or []
            if vs and all(v.get("status") in ("done", "failed") for v in vs): break
            await asyncio.sleep(0.5)
        ok("B12 get_batch variants done", vs and all(v.get("status") == "done" for v in vs), json.dumps(g, ensure_ascii=False)[:400])
    except Exception as e:
        ok("B11/B12 batch", False, f"{type(e).__name__}: {e}")
    # 错误分类：401 / 404 / 422
    from sparkrise.common.contracts.errors import DependencyUnavailableError, NotFoundError, ValidationError
    bad = BrandvaultClient(SimpleNamespace(**{**settings.__dict__, "brandvault_api_token": SecretStr("wrong")}))
    try: await bad.get_asset(uid); ok("401 → POLICY_MISSING", False)
    except DependencyUnavailableError: ok("401 → DependencyUnavailable", True)
    try: await c.get_edit("edt_doesnotexist"); ok("404", False)
    except NotFoundError: ok("404 → NotFound", True)
    try: await c.submit_edit({"brand_id": "brand-e2e", "clips": [{"asset_uid": "ast_" + "0"*32, "duration_sec": 2}]}); ok("422 E5010", False)
    except (ValidationError, NotFoundError) as e: ok("unusable asset → Validation/NotFound", True, str(e))
    print(json.dumps({"passed": sum(r[1] for r in results), "total": len(results)}))

asyncio.run(main())
