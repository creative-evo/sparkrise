"""分发「人工导出」素材包的**渲染器**（DS-06 落地，W4）。

## 与 plan ``export_render`` 的分工

plan 的导出产物是 `.docx`/`.xlsx`（计划文档），这里的产物是**发布素材包**：
视频 + 可选封面 + 可复制的标题/正文/话题。两者都遵守「纯函数，只做
数据 → 字节」——执行器负责读媒体、写对象存储、登记导出记录，渲染不碰 DB、
不碰对象存储、不读配置，因此可以脱离 MySQL/MinIO 全量测。

## 支持与不支持

``ManualExportRequest.format`` 白名单是 ``mp4|zip|pdf``。本仓**只实现**
``mp4``（原视频字节）与 ``zip``（视频 + 封面 + caption.txt）：

- ``pdf`` 对应图文（有序图片组）的导出，图文按用户裁决**后置**，所以这里
  没有渲染器——**显式失败**（抛 ``ValueError``），不静默产出空文件或
  改扩展名冒充成功。执行器把异常交给 ``run_dispatch`` 的 ``retry_or_dead``，
  run 落 ``dead``，运维 grep 得到「这个格式还没有渲染器」。

## 为什么 zip 里的条目用固定时间戳

``ZIP_DEFLATED`` + 固定 ``date_time``：同样的输入产出**同样的字节**，
导出重试不会产生「内容相同但哈希不同」的产物（与 plan ``export_render``
同口径，测试可比对两次渲染的一致性）。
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

#: 视频条目在 zip 里的固定文件名（发布素材包只可能有一个视频）。
_VIDEO_ENTRY = "video.mp4"
_COVER_ENTRY = "cover.jpg"
_CAPTION_ENTRY = "caption.txt"


def render_publish_export(
    *,
    export_format: str,
    video: Any,
    cover: Any,
    caption: dict[str, Any] | None,
) -> tuple[bytes, str, str]:
    """按 ``export_format`` 渲染发布素材包，返回 ``(字节, 内容类型, 扩展名)``。

    - ``video`` / ``cover``：media_loader 给的 ``{"filename", "content"}``
      或裸 ``bytes``（content 是字节）；
    - ``caption``：``{"title", "description", "tags"}``；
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

    # zip：视频 + 可选封面 + caption.txt
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        _writestr(zf, _VIDEO_ENTRY, video_bytes)
        cover_bytes = _bytes_of(cover)
        if cover_bytes is not None:
            _writestr(zf, _COVER_ENTRY, cover_bytes)
        _writestr(zf, _CAPTION_ENTRY, _caption_text(caption).encode("utf-8"))
    return buf.getvalue(), content_type, ext


def _writestr(zf: zipfile.ZipFile, name: str, content: bytes) -> None:
    info = zipfile.ZipInfo(name, date_time=(2026, 1, 1, 0, 0, 0))
    info.compress_type = zipfile.ZIP_DEFLATED
    zf.writestr(info, content)


def _bytes_of(value: Any) -> bytes | None:
    """media_loader 的 ``{filename, content}`` 或裸 ``bytes`` → 字节；拿不到返回 None。"""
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
    """caption → 可逐段复制的纯文本（标题/正文/话题分开，空段省略）。"""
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
        lines.append("话题：" + " ".join(t for t in tags if _text(t)))
    return "\n".join(lines) + ("\n" if lines else "")


def _text(value: Any) -> str:
    if value is None:
        return ""
    return str(value).strip()


__all__ = ["SUPPORTED_FORMATS", "render_publish_export"]
