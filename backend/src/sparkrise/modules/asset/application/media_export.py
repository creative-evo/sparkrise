"""素材包渲染器（DS-06 / AS-28 共用；caption 可选）。

## 为什么放在 asset

「视频 + 可选封面 + 可选 caption 文本」打包成 mp4/zip 是**通用媒体产物渲染**，
归属 asset 域（asset 拥有成品对象与导出记录）。distribution 的 DS-06 与 asset
的 AS-28 都从这里取渲染器，依赖方向是 distribution→asset（与 ExportRecordPort
同向），不出现 asset→distribution 的反向依赖。

## 支持与不支持

- ``mp4``：视频原字节；
- ``zip``：视频 + 可选封面 + 可选 caption.txt（caption 为空则不塞该条目）；
- ``pdf`` 对应图文导出（后置），**没有渲染器 → 显式抛 ``ValueError``**，
  不静默产出空文件或改扩展名冒充成功（执行器交给 ``run_dispatch`` 的
  ``retry_or_dead``，run 落 ``dead`` 可 grep）。

## 为什么 zip 里固定时间戳

``ZIP_DEFLATED`` + 固定 ``date_time``：同样输入产出**同样字节**，导出重试
不会产生「内容相同但哈希不同」的产物（与 plan ``export_render`` 同口径）。
"""

from __future__ import annotations

import io
import zipfile
from typing import Any

#: 支持的格式 → (扩展名, 内容类型)。**白名单在这里收口**。
SUPPORTED_FORMATS: dict[str, tuple[str, str]] = {
    "mp4": ("mp4", "video/mp4"),
    "zip": ("zip", "application/zip"),
}

#: zip 条目名（发布素材包只可能有一个视频 / 一个封面 / 一个文案）。
_VIDEO_ENTRY = "video.mp4"
_COVER_ENTRY = "cover.jpg"
_CAPTION_ENTRY = "caption.txt"


def render_publish_export(
    *,
    export_format: str,
    video: Any,
    cover: Any,
    caption: dict[str, Any] | None = None,
) -> tuple[bytes, str, str]:
    """按 ``export_format`` 渲染素材包，返回 ``(字节, 内容类型, 扩展名)``。

    - ``video`` / ``cover``：``{"filename", "content"}`` 或裸 ``bytes``；
    - ``caption``：``{"title", "description", "tags"}``，None/空则 zip 不含
      caption.txt（AS-28 不传文案，DS-06 传）；
    - 不支持的格式**抛 ``ValueError``**（见模块 docstring）。
    """
    fmt = str(export_format).strip().lower()
    spec = SUPPORTED_FORMATS.get(fmt)
    if spec is None:
        raise ValueError(
            f"导出格式 {export_format!r} 还没有渲染器（已支持 "
            f"{sorted(SUPPORTED_FORMATS)}）；不产出空文件冒充成功"
        )
    ext, content_type = spec

    video_bytes = _bytes_of(video)
    if video_bytes is None:
        raise ValueError("视频素材不可用，无法导出（不产出空文件）")

    if fmt == "mp4":
        return video_bytes, content_type, ext

    # zip：视频 + 可选封面 + 可选 caption.txt
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        _writestr(zf, _VIDEO_ENTRY, video_bytes)
        cover_bytes = _bytes_of(cover)
        if cover_bytes is not None:
            _writestr(zf, _COVER_ENTRY, cover_bytes)
        caption_text = _caption_text(caption)
        if caption_text:
            _writestr(zf, _CAPTION_ENTRY, caption_text.encode("utf-8"))
    return buf.getvalue(), content_type, ext


def _writestr(zf: zipfile.ZipFile, name: str, content: bytes) -> None:
    info = zipfile.ZipInfo(name, date_time=(2026, 1, 1, 0, 0, 0))
    info.compress_type = zipfile.ZIP_DEFLATED
    zf.writestr(info, content)


def _bytes_of(value: Any) -> bytes | None:
    """``{filename, content}`` 或裸 ``bytes`` → 字节；拿不到返回 None。"""
    if value is None:
        return None
    if isinstance(value, (bytes, bytearray)):
        return bytes(value)
    if isinstance(value, dict):
        content = value.get("content")
        if content is None:
            content = value.get("bytes")
        if content is None:
            content = value.get("data")
        if isinstance(content, (bytes, bytearray)):
            return bytes(content)
    return None


def _caption_text(caption: dict[str, Any] | None) -> str:
    """caption → 可逐段复制的纯文本；空 caption 返回空串（zip 不含该条目）。"""
    cap = caption if isinstance(caption, dict) else {}
    title = _text(cap.get("title"))
    description = _text(cap.get("description"))
    tags = [t for t in (cap.get("tags") or []) if _text(t)]

    lines: list[str] = []
    if title:
        lines.append(f"标题：{title}")
    if description:
        lines.append(f"正文：{description}")
    if tags:
        lines.append("话题：" + " ".join(tags))
    return "\n".join(lines) + ("\n" if lines else "")


def _text(value: Any) -> str:
    if value is None:
        return ""
    return str(value).strip()


__all__ = ["SUPPORTED_FORMATS", "render_publish_export"]
