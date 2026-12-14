"""``insight.import.read`` 文件读取适配器测试——**真读 CSV，不看形状**。

## 这些断言守什么

1. **真的读出正确行**：BOM + 中文表头 + GB18030 编码的 CSV 都能读；
   ``counts`` 列被解成 dict（否则下游每一行都会 row_rejected）。
2. **空文件 / 只有表头 → ``[]``**：不抛错，让调用方标 failed 并说明
   「没有任何数据行」（``tasks.py:296`` 的行为）。
3. **超限拒绝而不是截断**：行数超上限必须抛错（静默截断等于丢数据）。
4. **对象键 → ``PortNotConfiguredError``**：既不是路径也不是 URL 的 key
   不能被「猜」成路径（会读到别人的文件或什么都读不到）。
5. **下游契约可用**：读出来的行能过 `ImportRow` 校验（这是真正的接口）。
"""

from __future__ import annotations

import csv
import io
import json
from pathlib import Path

import httpx
import pytest

from sparkrise.common.config.settings import Settings
from sparkrise.common.contracts.errors import ValidationError
from sparkrise.common.external_ports import PortNotConfiguredError
from sparkrise.modules.insight.application.tasks import ImportRow, _parse_row
from sparkrise.modules.insight.infrastructure.adapters.file_import_reader import (
    FileImportReader,
)

#: 一份「运营后台常见形态」的 CSV：表头用接口字段名（`ImportRow` 白名单）
_HEADER = (
    "content_id,platform,platform_account_ref,metric_date,"
    "window_start,window_end,counts,spend,revenue,currency\n"
)


def _settings() -> Settings:
    return Settings(
        release_id="test-release",
        db_user="sr_web",
        db_password="pwd",
        redis_cache_password="pwd",
        redis_work_password="pwd",
    )


def _csv_row(
    content_id: str = "c_1",
    *,
    views: int = 10,
    platform: str = "douyin",
    account: str = "acc_1",
) -> str:
    """用 ``csv.writer`` 造一行（**引号转义交给标准库**，手写会把 JSON 写坏）。"""
    buffer = io.StringIO()
    csv.writer(buffer, lineterminator="\n").writerow(
        [
            content_id,
            platform,
            account,
            "2026-12-01",
            "2026-12-01T00:00:00",
            "2026-12-02T00:00:00",
            json.dumps({"views": views}),
            "12.50",
            "30.00",
            "CNY",
        ]
    )
    return buffer.getvalue()


# ---------------------------------------------------------------------------
# 真读
# ---------------------------------------------------------------------------


class TestRealCsv:
    async def test_bom_csv_is_read_and_counts_becomes_dict(self, tmp_path: Path) -> None:
        """Excel 导出的 UTF-8 BOM CSV：表头不能带 ``\\ufeff``，counts 要成 dict。"""
        path = tmp_path / "bom.csv"
        path.write_bytes(b"\xef\xbb\xbf" + (_HEADER + _csv_row()).encode("utf-8"))

        reader = FileImportReader(_settings())
        rows = await reader(file_key=str(path), file_format="csv")

        assert len(rows) == 1
        row = rows[0]
        assert "content_id" in row, f"表头解析坏了：{sorted(row)}"
        assert row["content_id"] == "c_1"
        assert row["counts"] == {"views": 10}
        assert row["spend"] == "12.50"

        # 下游契约：能直接过 ImportRow 校验（这是真正的验收点）
        parsed = ImportRow.model_validate(row)
        assert parsed.counts == {"views": 10}
        assert parsed.currency == "CNY"

    async def test_gb18030_csv_is_read(self, tmp_path: Path) -> None:
        """国内后台常导 GBK：中文值不能变成乱码。"""
        path = tmp_path / "gbk.csv"
        row = _csv_row("c_2", platform="小红书")
        row = row.replace("2026-12-01", "2026-12-03").replace("2026-12-02", "2026-12-04")
        path.write_bytes((_HEADER + row).encode("gb18030"))

        rows = await FileImportReader(_settings())(file_key=str(path), file_format="csv")
        assert rows[0]["platform"] == "小红书"

    async def test_multi_rows_parse_and_blank_lines_dropped(self, tmp_path: Path) -> None:
        path = tmp_path / "multi.csv"
        path.write_bytes(
            (_HEADER + _csv_row("c_1") + _csv_row("c_2", views=99) + "\n\n\n").encode("utf-8")
        )
        rows = await FileImportReader(_settings())(file_key=str(path), file_format="csv")
        assert [r["content_id"] for r in rows] == ["c_1", "c_2"]
        assert rows[1]["counts"] == {"views": 99}

    async def test_json_format_array_of_objects(self, tmp_path: Path) -> None:
        path = tmp_path / "in.json"
        path.write_text(
            json.dumps(
                [
                    {
                        "content_id": "c_9",
                        "platform": "douyin",
                        "platform_account_ref": "acc_1",
                        "metric_date": "2026-12-01",
                        "window_start": "2026-12-01T00:00:00",
                        "window_end": "2026-12-02T00:00:00",
                        "counts": {"views": 3},
                    }
                ],
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        rows = await FileImportReader(_settings())(file_key=str(path), file_format="json")
        assert rows[0]["counts"] == {"views": 3}

    async def test_bad_row_still_yields_row_error_not_exception(
        self, tmp_path: Path
    ) -> None:
        """一行缺字段：读取层不抛错，由下游记 row error（只影响这一行）。"""
        path = tmp_path / "bad.csv"
        path.write_bytes(
            (
                _HEADER
                + _csv_row("c_ok")
                + "c_bad,douyin,,,,,,,,\n"  # 缺 metric_date / window / counts
            ).encode("utf-8")
        )
        rows = await FileImportReader(_settings())(file_key=str(path), file_format="csv")
        parsed, column, code = _parse_row(rows[1])
        assert parsed is None
        # 缺多个字段时下游按固定顺序取第一个缺失列名（platform_account_ref
        # 之后才是 metric_date）——断言「报的是一个真实缺失列」即可
        assert column in {
            "platform_account_ref",
            "metric_date",
            "window_start",
            "window_end",
            "counts",
        }
        assert code == "missing_field"


# ---------------------------------------------------------------------------
# 空文件 / 只有表头
# ---------------------------------------------------------------------------


class TestEmpty:
    async def test_empty_file_returns_empty_list(self, tmp_path: Path) -> None:
        path = tmp_path / "empty.csv"
        path.write_bytes(b"")
        rows = await FileImportReader(_settings())(file_key=str(path), file_format="csv")
        assert rows == []

    async def test_header_only_returns_empty_list(self, tmp_path: Path) -> None:
        path = tmp_path / "header.csv"
        path.write_bytes(_HEADER.encode("utf-8"))
        rows = await FileImportReader(_settings())(file_key=str(path), file_format="csv")
        assert rows == []


# ---------------------------------------------------------------------------
# 边界与显式失败
# ---------------------------------------------------------------------------


class TestLimits:
    async def test_row_limit_exceeded_raises_instead_of_truncating(
        self, tmp_path: Path
    ) -> None:
        """变异靶点：把「超限抛错」改成「截断」→ 本用例必须红。"""
        path = tmp_path / "big.csv"
        path.write_bytes((_HEADER + _csv_row("c_1") + _csv_row("c_2")).encode("utf-8"))
        reader = FileImportReader(_settings(), max_rows=1)
        with pytest.raises(ValidationError) as err:
            await reader(file_key=str(path), file_format="csv")
        assert "上限" in err.value.message

    async def test_object_key_is_port_not_configured(self, tmp_path: Path) -> None:
        """对象键（既不是路径也不是 URL）→ 显式失败，不猜路径。"""
        reader = FileImportReader(_settings())
        with pytest.raises(PortNotConfiguredError) as err:
            await reader(
                file_key="assets/t1/2026/12/import-abc.csv", file_format="csv"
            )
        assert err.value.capability == "insight.import.read"

    async def test_unsupported_format_rejected(self, tmp_path: Path) -> None:
        path = tmp_path / "a.csv"
        path.write_text("a\n1\n", encoding="utf-8")
        with pytest.raises(ValidationError):
            await FileImportReader(_settings())(file_key=str(path), file_format="parquet")

    async def test_undecodable_bytes_raise(self, tmp_path: Path) -> None:
        """既不是 UTF-8 也不是 GB18030 → 报「编码不受支持」，不猜 latin-1。"""
        path = tmp_path / "weird.csv"
        path.write_bytes(b"content_id\n\x81\x8d\x8f\x90\x9d\n")
        with pytest.raises(ValidationError) as err:
            await FileImportReader(_settings())(file_key=str(path), file_format="csv")
        assert "编码" in err.value.message

    async def test_bytes_limit(self, tmp_path: Path) -> None:
        path = tmp_path / "big.csv"
        path.write_bytes((_HEADER + _csv_row()).encode("utf-8"))
        reader = FileImportReader(_settings(), max_bytes=10)
        with pytest.raises(ValidationError):
            await reader(file_key=str(path), file_format="csv")


# ---------------------------------------------------------------------------
# HTTP 形态（与 storage.presign_get 对接）
# ---------------------------------------------------------------------------


class TestHttpSource:
    async def test_presigned_url_is_fetched(self) -> None:
        body = (_HEADER + _csv_row("c_http")).encode("utf-8")

        def handler(request: httpx.Request) -> httpx.Response:
            assert request.url.params.get("X-Amz-Signature") == "sig"
            return httpx.Response(200, content=body)

        client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        reader = FileImportReader(_settings(), client=client)
        rows = await reader(
            file_key="https://minio.local/bucket/x.csv?X-Amz-Signature=sig",
            file_format="csv",
        )
        assert rows[0]["content_id"] == "c_http"
        await client.aclose()

    async def test_http_error_is_explicit(self) -> None:
        client = httpx.AsyncClient(
            transport=httpx.MockTransport(lambda _r: httpx.Response(403))
        )
        reader = FileImportReader(_settings(), client=client)
        with pytest.raises(ValidationError):
            await reader(file_key="https://minio.local/x.csv", file_format="csv")
        await client.aclose()


# ---------------------------------------------------------------------------
# xlsx：没装 openpyxl 时必须显式失败
# ---------------------------------------------------------------------------


def test_xlsx_without_openpyxl_raises_port_not_configured(tmp_path: Path) -> None:
    import importlib.util

    if importlib.util.find_spec("openpyxl") is not None:
        pytest.skip("本机装了 openpyxl：此用例针对「没装就显式失败」的分支")

    path = tmp_path / "a.xlsx"
    path.write_bytes(b"PK\x03\x04 not really an xlsx")

    async def _run() -> None:
        with pytest.raises(PortNotConfiguredError):
            await FileImportReader(_settings())(file_key=str(path), file_format="xlsx")

    import asyncio

    asyncio.run(_run())
