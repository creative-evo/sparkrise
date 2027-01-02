"""``production.render`` 的 brandvault 适配器：实拍混剪出片（启用 brandvault 时替代本机 ffmpeg 幻灯片）。

## 契约（与 ``ffmpeg_render`` 同一出口）

```python
produced = port(task_id=..., tenant_id=..., stage="render", source_snapshot=<port_snapshot(task)>, payload=...)
step = StepResult.model_validate(produced)   # {"progress", "settle", "shots"}
```

本适配器声明 ``wants_trusted_snapshot = True``，任务层因此用 ``trusted_render_snapshot`` 构造输入：
客户端快照只提供展示参数（``ratio`` / ``target_duration`` / ``channel``），**计费、品牌、素材**全在
``_trusted`` 下由服务端给出（``cost_points`` / ``brand_id`` / ``asset_uids`` / ``script_snapshot``）。
本适配器**只读 ``_trusted``**，不读客户端的点数、品牌 ID、sha256；缺 ``_trusted`` 直接拒绝。
返回的 ``shots`` 供任务层结算前复核素材许可，复核后不落库。

## 流程

1. **组时间线**：脚本快照里有分镜（``storyboard`` / ``shots`` / ``scenes``）→ 每个分镜一段，
   画面用分镜的画面描述让 brandvault 检索已授权镜头（``query``），字幕用口播文案；
   没有分镜 → 用用户选的素材（``asset_refs``）按目标时长平均分段。
2. **提交** ``POST /ai/edits``，``request_id = sr-render-<task_id>``：worker 重试 / 重启后重投
   拿到的是同一个剪辑任务，不会重复渲染。
3. **轮询**到 ``done`` / ``failed``（间隔、总上限见 ``brandvault_render_*`` 配置）。
4. **产物回存**本系统对象存储：``artifacts/{tenant}/production/render/{task}/video.mp4``，
   出片凭证 ``manifest.json`` 同目录。
5. 返回 ``progress=100`` + ``settle``（点数 = 冻结点数；``billing_command_id = render:<task>``
   与 ffmpeg 适配器一致，保证结算幂等）+ ``shots``（实际用到的镜头）。

## 失败语义（任务层统一「先落失败、再退点」）

| 情况 | 抛 | 说明 |
| --- | --- | --- |
| 素材无授权 / 渠道不符 / 字幕命中禁用词 / 检索不到镜头 | ``ValidationError``（422，brandvault 原文） | 不可重试，提示用户 |
| brandvault 渲染失败且 ``retryable=false`` | ``ValidationError`` | 坏素材等 |
| 渲染超时 / 网络 / 5xx / ``retryable=true`` | ``DependencyUnavailableError`` | 可重试；同 request_id 不重复渲染 |

## 时长

一次调用同步轮询到出片完成，受 Celery 软 / 硬时限（840 / 900 秒）约束，所以
``brandvault_render_timeout_seconds`` 上限 780 秒、默认 600 秒。worker-media 并发为 1，
出片期间同队列的素材解析会排队——上量前应把出片挪到独立队列或改成提交后异步续查。
"""

from __future__ import annotations

import asyncio
import json
import math
import os
import re
import time
from collections.abc import Awaitable, Callable
from typing import Any

from sparkrise.common.config.settings import Settings
from sparkrise.common.contracts.errors import (
    DependencyUnavailableError,
    ReasonCode,
    ValidationError,
)
from sparkrise.common.observability.logging import get_logger, log_extra
from sparkrise.common.providers.brandvault import BrandvaultClient
from sparkrise.common.storage import (
    ObjectStoragePort,
    assert_safe_id_segment,
    build_object_storage,
)

log = get_logger("production.adapters.brandvault_render")


def _points_billing_disabled() -> bool:
    """点数功能关闭（``SPARKRISE_POINTS_ENABLED=false``）：出片按 0 点执行。"""
    from sparkrise.modules.account.infrastructure.adapters.points_port import (
        points_enabled,
    )

    return not points_enabled()

RATIO_TO_RESOLUTION = {
    "9:16": "1080x1920",
    "3:4": "1080x1440",
    "16:9": "1920x1080",
    "1:1": "1080x1080",
}
MAX_TOTAL_SEC = 180.0
MIN_CLIP_SEC = 1.0
_BOARD_KEYS = ("storyboard", "shots", "scenes")
_CAPTION_KEYS = ("voiceover", "narration", "line", "dialogue", "subtitle", "caption", "口播", "台词", "文案")
_VISUAL_KEYS = ("visual", "picture", "scene", "description", "shot", "画面", "镜头", "场景")
_DURATION_KEYS = ("duration_sec", "duration", "seconds", "时长")


def asset_uid_from_sha256(sha256_hex: str) -> str:
    """brandvault 的素材 UID 由内容哈希派生（与其 ``brandvault.content_address`` 一致）。"""
    return "ast_" + sha256_hex[:32]


def _first_text(item: dict[str, Any], keys: tuple[str, ...]) -> str:
    for k in keys:
        v = item.get(k)
        if isinstance(v, str) and v.strip():
            return " ".join(v.split())
    return ""


def _duration(item: dict[str, Any]) -> float | None:
    for k in _DURATION_KEYS:
        v = item.get(k)
        try:
            if v is not None and float(v) > 0:
                return float(v)
        except (TypeError, ValueError):
            continue
    return None


def storyboard_of(snapshot: dict[str, Any]) -> list[dict[str, Any]]:
    script = snapshot.get("script_snapshot") or {}
    if not isinstance(script, dict):
        return []
    for key in _BOARD_KEYS:
        board = script.get(key)
        if isinstance(board, list) and board:
            return [b for b in board if isinstance(b, dict)]
    return []


def build_clips(snapshot: dict[str, Any], uids: list[str]) -> list[dict[str, Any]]:
    """分镜优先；否则按所选素材平均分段。总时长压到 180 秒内。"""
    board = storyboard_of(snapshot)
    target = float(snapshot.get("target_duration") or 30)
    clips: list[dict[str, Any]] = []
    if board:
        default = max(MIN_CLIP_SEC, target / len(board))
        for i, item in enumerate(board):
            caption = _first_text(item, _CAPTION_KEYS)
            visual = _first_text(item, _VISUAL_KEYS)
            dur = _duration(item) or default
            query = (visual or caption)[:200]
            if query:
                clip: dict[str, Any] = {"query": query}
            elif uids:
                clip = {"asset_uid": uids[i % len(uids)]}
            else:
                raise ValidationError(message=f"分镜 {i + 1} 没有画面描述或口播文案，也没有选素材，无法匹配镜头",
                                      reason=ReasonCode.VALIDATION_FAILED, http_status=422)
            clip.update(duration_sec=round(min(dur, 60.0), 3), caption=caption[:200])
            clips.append(clip)
    elif uids:
        per = max(MIN_CLIP_SEC, min(60.0, target / len(uids)))
        clips = [{"asset_uid": uid, "duration_sec": round(per, 3), "caption": ""} for uid in uids]
    else:
        raise ValidationError(message="没有分镜也没有选素材：实拍混剪至少需要其一",
                              reason=ReasonCode.VALIDATION_FAILED, http_status=422)
    total = sum(c["duration_sec"] for c in clips)
    if total > MAX_TOTAL_SEC:
        scale = MAX_TOTAL_SEC / total
        for c in clips:
            c["duration_sec"] = round(max(MIN_CLIP_SEC * 0.5, c["duration_sec"] * scale), 3)
    return clips[:60]


def build_render_key(*, tenant_id: str, task_id: str, name: str) -> str:
    safe_tenant = assert_safe_id_segment(tenant_id, field="tenant_id")
    safe_task = assert_safe_id_segment(task_id, field="task_id")
    return f"artifacts/{safe_tenant}/production/render/{safe_task}/{name}"


class BrandvaultRenderAdapter:
    #: 任务层据此改用 ``trusted_render_snapshot``（服务端解析的计费 / 品牌 / 素材）
    wants_trusted_snapshot = True

    def __init__(
        self,
        settings: Settings,
        *,
        client: BrandvaultClient | None = None,
        storage: ObjectStoragePort | None = None,
        sleep: Callable[[float], Any] = asyncio.sleep,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._client = client or BrandvaultClient(settings)
        self._storage = storage or build_object_storage(settings)
        self._poll = float(settings.brandvault_render_poll_seconds)
        self._limit = float(settings.brandvault_render_timeout_seconds)
        self._sleep, self._clock = sleep, clock

    async def __call__(
        self,
        *,
        task_id: str,
        tenant_id: str,
        stage: str,
        source_snapshot: dict[str, Any] | None,
        payload: dict[str, Any] | None = None,
        resume_edit_id: str | None = None,
        persist_edit_id: Callable[[str], Awaitable[None]] | None = None,
    ) -> dict[str, Any]:
        snapshot = dict(source_snapshot or {})
        trusted = snapshot.get("_trusted")
        if not isinstance(trusted, dict) or not trusted.get("brand_id"):
            # 没有服务端解析结果就不出片：绝不退回去信客户端的品牌 / 素材
            raise DependencyUnavailableError(message="出片输入未经服务端解析（缺 _trusted），拒绝执行",
                                             reason=ReasonCode.POLICY_MISSING)
        actual_points = int(trusted.get("cost_points") or 0)
        if actual_points <= 0 and not _points_billing_disabled():
            raise ValidationError(message="任务没有冻结点数，不能出片结算", reason=ReasonCode.VALIDATION_FAILED)
        uids = [str(u) for u in trusted.get("asset_uids") or []]
        clips = build_clips({"target_duration": snapshot.get("target_duration"),
                             "script_snapshot": trusted.get("script_snapshot") or {}}, uids)
        brand_id = str(trusted["brand_id"])
        body = {
            "brand_id": brand_id,
            "request_id": f"sr-render-{task_id}"[:128],
            "clips": clips,
            "keep_original_audio": True,
            "resolution": RATIO_TO_RESOLUTION.get(str(snapshot.get("ratio") or "9:16"), "1080x1920"),
            "burn_captions": True,
        }
        channel = snapshot.get("channel")
        if isinstance(channel, str) and channel.strip():
            body["channel"] = channel.strip()

        if resume_edit_id:
            # 重投恢复：已持久化 BV 编辑 ID，只查单、不重复提交（66 §28 / GAP-05）
            bv_edit_id = resume_edit_id
        else:
            accepted = await self._client.submit_edit(body)
            if not isinstance(accepted.get("edit_id"), str) or not accepted["edit_id"].strip():
                raise ValidationError(message="渲染受理缺少编辑 ID", reason=ReasonCode.VALIDATION_FAILED)
            bv_edit_id = str(accepted["edit_id"])
            if persist_edit_id is not None:
                # submit 成功后立即持久化：即使后续轮询/下载崩溃，重投也能只查单
                await persist_edit_id(bv_edit_id)
        edit = await self._wait(bv_edit_id, task_id)

        if edit.get("edit_id") != bv_edit_id:
            raise ValidationError(message="渲染回执 ID 不一致", reason=ReasonCode.VALIDATION_FAILED)
        timeline = edit.get("timeline")
        sources = (edit.get("manifest") or {}).get("sources") or []
        verified = {s["asset_uid"] for s in sources if isinstance(s, dict) and s.get("asset_uid")
                    and len(str(s.get("sha256", ""))) == 64
                    and asset_uid_from_sha256(str(s["sha256"])) == s["asset_uid"]}
        if not isinstance(timeline, list) or len(timeline) != len(clips) or any(
            not isinstance(shot, dict) or shot.get("asset_uid") not in verified
            or not shot.get("license_id") or not shot.get("chunk_id")
            or (uids and shot["asset_uid"] not in uids) for shot in timeline
        ):
            raise ValidationError(message="成片来源、许可或时间线证据不足", reason=ReasonCode.VALIDATION_FAILED)
        end = 0.0
        for index, (shot, clip) in enumerate(zip(timeline, clips, strict=True)):
            bounds = [shot.get(k) for k in ("source_start", "source_end", "out_start", "out_end")]
            if (shot.get("index") != index or any(
                type(v) not in (int, float) or not math.isfinite(v) or v < 0 for v in bounds
            ) or bounds[0] >= bounds[1] or bounds[2] >= bounds[3] or bounds[2] < end
                    or bounds[3] > MAX_TOTAL_SEC or shot.get("caption", "") != clip.get("caption", "")
                    or (clip.get("asset_uid") and clip["asset_uid"] != shot["asset_uid"])):
                raise ValidationError(message="渲染时间轴与确认输入不符", reason=ReasonCode.VALIDATION_FAILED)
            end = bounds[3]
        local = await self._client.download_edit_video(edit["edit_id"])
        try:
            with open(local, "rb") as fh:
                data = fh.read()
        finally:
            os.unlink(local)
        if len(data) < 12 or data[4:8] != b"ftyp":
            raise ValidationError(message="产物不是 MP4 容器", reason=ReasonCode.VALIDATION_FAILED)
        output_key = build_render_key(tenant_id=tenant_id, task_id=task_id, name="video.mp4")
        # Check every required download before writing any artifact.
        # B10（66 §9.3/§23.2）：字幕文件单独下载并存 artifact；无字幕 404 = None。
        # 要求字幕（burn_captions/时间轴有字幕）却缺 → 视为不完整，阻断采纳。
        subtitles_key: str | None = None
        subtitles_path = await self._client.download_edit_subtitles(str(edit["edit_id"]))
        if subtitles_path is not None:
            try:
                with open(subtitles_path, "rb") as fh:
                    srt_bytes = fh.read()
            finally:
                os.unlink(subtitles_path)
            subtitles_key = build_render_key(
                tenant_id=tenant_id, task_id=task_id, name="subtitles.srt"
            )
            try:
                subtitles = srt_bytes.decode("utf-8-sig")
            except UnicodeDecodeError as exc:
                raise ValidationError(message="字幕编码无效", reason=ReasonCode.VALIDATION_FAILED) from exc
            if not re.search(r"(?m)^\d{2}:[0-5]\d:[0-5]\d,\d{3} --> \d{2}:[0-5]\d:[0-5]\d,\d{3}\r?$", subtitles):
                raise ValidationError(message="字幕时间码无效", reason=ReasonCode.VALIDATION_FAILED)
        elif any(c.get("caption") for c in clips):
            # 有时间轴字幕却取不到字幕文件：阻断采纳（不把不完整产物当成功）
            raise ValidationError(
                message="渲染产物缺少字幕文件（要求字幕却缺失）",
                reason=ReasonCode.VALIDATION_FAILED,
                http_status=422,
            )
        await self._storage.put_object(bucket="artifact", object_key=output_key, body=data,
                                       content_type="video/mp4")
        if subtitles_key:
            await self._storage.put_object(
                bucket="artifact",
                object_key=subtitles_key,
                body=srt_bytes,
                content_type="application/x-subrip",
            )
        manifest_key = build_render_key(tenant_id=tenant_id, task_id=task_id, name="manifest.json")
        await self._storage.put_object(
            bucket="artifact", object_key=manifest_key,
            body=json.dumps(edit.get("manifest") or {}, ensure_ascii=False).encode("utf-8"),
            content_type="application/json",
        )
        log.info("brandvault 出片完成", extra=log_extra(
            event_name="production.render.brandvault.done", operation_id=task_id,
            safe_reason=f"clips={len(clips)} bytes={len(data)}"))
        shots = [
            {"index": t.get("index"), "asset_uid": t.get("asset_uid"), "chunk_id": t.get("chunk_id"),
             "kind": t.get("kind"), "source_start": t.get("source_start"), "source_end": t.get("source_end"),
             "out_start": t.get("out_start"), "out_end": t.get("out_end"), "caption": t.get("caption"),
             "matched_by": t.get("matched_by"), "license_id": t.get("license_id")}
            for t in edit.get("timeline") or []
        ]
        return {
            "progress": 100,
            "settle": {
                "actual_points": actual_points,
                "billing_command_id": f"render:{task_id}",
                "artifact_id": None,
                "output_key": output_key,
                "cover_key": None,
                "ai_label": True,  # brandvault 强制加显式角标 + 隐式元数据标识
            },
            "shots": shots or None,  # 任务层结算前复核用，复核后丢弃
        }

    async def _wait(self, edit_id: str, task_id: str) -> dict[str, Any]:
        deadline = self._clock() + self._limit
        while True:
            edit = await self._client.get_edit(edit_id)
            status = edit.get("status")
            if status == "done":
                return edit
            if status == "failed":
                msg = str(edit.get("error_message") or "渲染失败")
                if edit.get("retryable"):
                    raise DependencyUnavailableError(message=f"出片失败（可重试）：{msg}",
                                                     reason=ReasonCode.DEPENDENCY_TIMEOUT)
                raise ValidationError(message=f"出片失败：{msg}", reason=ReasonCode.VALIDATION_FAILED,
                                      http_status=422)
            if self._clock() > deadline:
                raise DependencyUnavailableError(
                    message=f"出片超过 {self._limit:.0f} 秒未完成（可重试，不会重复渲染）",
                    reason=ReasonCode.DEPENDENCY_TIMEOUT)
            await self._sleep(self._poll)


__all__ = ["BrandvaultRenderAdapter", "RATIO_TO_RESOLUTION", "asset_uid_from_sha256", "build_clips",
           "build_render_key"]
