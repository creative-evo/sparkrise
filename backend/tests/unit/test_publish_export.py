"""``render_publish_export`` 纯渲染器测试（DS-06 落地 / W4）。

全部无 DB、无对象存储：渲染器是「数据 → 字节」的纯函数，这里只验证
字节与结构正确。执行器链路的 DB/存储行为见 ``test_distribution_export_executor.py``。
"""

from __future__ import annotations

import io
import zipfile

import pytest

from sparkrise.modules.asset.application.media_export import (
    render_publish_export,
)

VIDEO = b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 64
COVER = b"\xff\xd8\xff\xe0" + b"\x00" * 64
CAPTION = {
    "title": "双十一预热 · 口播",
    "description": "每天早上，都像赶一场接力。",
    "tags": ["冷萃咖啡", "晨间通勤"],
}


def _dict_media(content: bytes, filename: str = "video.mp4") -> dict:
    return {"filename": filename, "content": content}


class TestMp4:
    def test_mp4_returns_raw_video_bytes(self) -> None:
        body, content_type, ext = render_publish_export(
            export_format="mp4",
            video=_dict_media(VIDEO),
            cover=None,
            caption=CAPTION,
        )
        assert body == VIDEO
        assert content_type == "video/mp4"
        assert ext == "mp4"

    def test_mp4_accepts_bare_bytes(self) -> None:
        body, _, _ = render_publish_export(
            export_format="mp4", video=VIDEO, cover=None, caption=None
        )
        assert body == VIDEO

    def test_mp4_without_video_fails(self) -> None:
        with pytest.raises(ValueError):
            render_publish_export(
                export_format="mp4", video=None, cover=None, caption=CAPTION
            )


class TestZip:
    def test_zip_contains_video_cover_and_caption(self) -> None:
        body, content_type, ext = render_publish_export(
            export_format="zip",
            video=_dict_media(VIDEO),
            cover=_dict_media(COVER, "cover.jpg"),
            caption=CAPTION,
        )
        assert content_type == "application/zip"
        assert ext == "zip"

        zf = zipfile.ZipFile(io.BytesIO(body))
        assert set(zf.namelist()) == {"video.mp4", "cover.jpg", "caption.txt"}
        assert zf.read("video.mp4") == VIDEO
        assert zf.read("cover.jpg") == COVER
        caption_text = zf.read("caption.txt").decode("utf-8")
        assert "标题：双十一预热 · 口播" in caption_text
        assert "正文：每天早上，都像赶一场接力。" in caption_text
        assert "话题：冷萃咖啡 晨间通勤" in caption_text

    def test_zip_without_cover_omits_cover_entry(self) -> None:
        body, _, _ = render_publish_export(
            export_format="zip", video=_dict_media(VIDEO), cover=None, caption=CAPTION
        )
        names = zipfile.ZipFile(io.BytesIO(body)).namelist()
        assert "cover.jpg" not in names
        assert "video.mp4" in names
        assert "caption.txt" in names

    def test_zip_without_caption_omits_caption_txt(self) -> None:
        # caption 为空（AS-28 不传文案）→ 不塞 caption.txt
        body, _, _ = render_publish_export(
            export_format="zip", video=_dict_media(VIDEO), cover=None, caption=None
        )
        names = zipfile.ZipFile(io.BytesIO(body)).namelist()
        assert "caption.txt" not in names
        assert "video.mp4" in names

    def test_zip_deterministic_bytes(self) -> None:
        a, _, _ = render_publish_export(
            export_format="zip", video=_dict_media(VIDEO), cover=None, caption=CAPTION
        )
        b, _, _ = render_publish_export(
            export_format="zip", video=_dict_media(VIDEO), cover=None, caption=CAPTION
        )
        assert a == b, "同样输入必须产同样字节（导出重试不产生哈希漂移）"


class TestUnsupported:
    def test_pdf_is_unsupported_and_fails(self) -> None:
        """pdf 对应图文导出（后置）：显式失败，不产空文件冒充成功。"""
        with pytest.raises(ValueError):
            render_publish_export(
                export_format="pdf", video=_dict_media(VIDEO), cover=None, caption=CAPTION
            )

    def test_unknown_format_fails(self) -> None:
        with pytest.raises(ValueError):
            render_publish_export(
                export_format="docx", video=_dict_media(VIDEO), cover=None, caption=None
            )
