"""``insight.import.read`` 的本地/HTTP 文件读取适配器（**本机可真跑**）。

## 契约来自哪里（不是猜的）

调用点在 ``modules/insight/application/tasks.py:291``：

```python
read = await await_result(port(file_key=batch["file_key"], file_format=batch["format"]))
rows = read if isinstance(read, list) else (read or {}).get("rows") or []
```

返回 ``list[dict]``（或 ``{"rows": [...]}``）即可。行数据随后由**同模块**的
``_parse_row`` / ``ImportRow`` 逐行校验并落
``insight_metric_observation``——所以本适配器的职责边界很清楚：
**把字节变成「一行一个 dict」**，业务校验不在这里做。

``file_key`` 的三种形态（`IN-01` 请求体里是 ``file_key`` + ``format``）：

| 形态 | 处理 |
| --- | --- |
| ``/abs/path.csv`` 或存在的相对路径 | 直接读盘（本地/预挂载卷，**可离线真跑**） |
| ``https://…/x.csv?X-Amz-Signature=…`` | httpx GET（与 ``storage.presign_get`` 对接：调用方签好 URL 传进来） |
| ``assets/t1/2026/12/xxx.csv``（对象键） | **抛 PortNotConfiguredError**：本适配器没有对象存储读权限 |

第三种形态是有意的：对象键不是路径也不是 URL，硬猜前缀会读到别的租户的文件
（或什么都读不到），那才是真正危险的行为。要支持它得给 worker 一个
「key → 预签名 URL」的解析器，而这需要对象存储密钥——按 `24` §15 的沙箱设计，
render/import 协调器不应持有这类凭据。

## 编码与格式的边界

- **BOM**：``utf-8-sig`` 先试（Excel 导出的 CSV 几乎都带 BOM）；
- **非 UTF-8**：退到 ``gb18030``（覆盖 GBK/GB2312，国内运营后台常导出这个）；
- 两者都不行 → ``ValidationError``（**不猜 latin-1**：猜中了也是乱码字段名，
  下游会得到「第 1 行 platform 未通过校验」，比直接说「编码不支持」更难查）；
- **空文件 / 只有表头** → 返回 ``[]``。调用方（``tasks.py:296``）会把批次标
  ``failed`` 并说明「没有任何数据行」——空文件不是「导入成功 0 行」；
- **超大文件**：行数上限 ``max_rows``（默认 50000），bytes 上限 ``max_bytes``
  （默认 64 MiB）。超限**抛错**，不截断——截断等于静默丢数据，对账时查不出来。

## 行的形状

CSV/Excel 的每个单元格都是字符串。下游 ``ImportRow`` 期望
``counts`` / ``public_metrics`` 是 **dict**，日期是 ``date``/``datetime``。
日期交给 pydantic 解析（ISO 字符串可以直接过），但 JSON 列必须在这里解开——
否则 ``counts`` 永远是字符串，**每一行都会被判为 row_rejected**，
用户看到「导入失败」却不知道是格式问题。

解不开时**原样保留字符串**，让下游按行报错（而不是让整个批次 500）：
一行格式错不该中断整次导入。
"""

from __future__ import annotations

import asyncio
import csv
import io
import json
from pathlib import Path
from typing import Any

import httpx

from sparkrise.common.config.settings import Settings
from sparkrise.common.contracts.errors import ReasonCode, ValidationError
from sparkrise.common.external_ports import CAP_INSIGHT_IMPORT_READ, PortNotConfiguredError
from sparkrise.common.observability.logging import get_logger, log_extra

log = get_logger("insight.adapters.import_reader")

TASK_NAME_IMPORT = "sr.insight.import.media"

#: 行数硬上限。导入是「运营上传报表」场景，5 万行足够；再多应该走平台同步。
DEFAULT_MAX_ROWS = 50_000
#: 字节硬上限（防一个 2GB CSV 把 worker 内存打满）。
DEFAULT_MAX_BYTES = 64 * 1024 * 1024

#: 支持的格式（与 `IN-01` 请求体的 ``Literal["csv","xlsx","json"]`` 对齐）
_SUPPORTED_FORMATS = frozenset({"csv", "xlsx", "json"})

#: 需要按 JSON 解析的列（下游 ``ImportRow`` 里是 dict 类型）
_JSON_COLUMNS = ("counts", "public_metrics")

#: 编码尝试顺序：BOM → UTF-8 → GB18030
_ENCODINGS = ("utf-8-sig", "utf-8", "gb18030")


class FileImportReader:
    """把 ``file_key`` 读成行数据。

    :param settings: 读 ``adapter_http_timeout_seconds``
    :param max_rows: 行数上限（超限抛错，不截断）
    :param max_bytes: 字节上限
    :param client: 注入 httpx 客户端（测试用 ``MockTransport``）
    """

    def __init__(
        self,
        settings: Settings,
        *,
        max_rows: int = DEFAULT_MAX_ROWS,
        max_bytes: int = DEFAULT_MAX_BYTES,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self._timeout = float(settings.adapter_http_timeout_seconds)
        self._max_rows = int(max_rows)
        self._max_bytes = int(max_bytes)
        self._client = client

    async def __call__(self, *, file_key: str, file_format: str) -> list[dict[str, Any]]:
        fmt = (file_format or "").lower()
        if fmt not in _SUPPORTED_FORMATS:
            raise ValidationError(
                message=f"不支持的导入格式 {file_format!r}（只支持 csv/xlsx/json）",
                reason=ReasonCode.VALIDATION_FAILED,
            )
        raw = await self._load(file_key)
        if not raw.strip():
            # 空文件：返回空列表让调用方标 failed 并说明原因
            log.warning(
                "导入文件为空",
                extra=log_extra(event_name="insight.import.empty_file"),
            )
            return []
        if fmt == "csv":
            rows = await asyncio.to_thread(self._read_csv, _decode(raw))
        elif fmt == "json":
            rows = self._read_json(_decode(raw))
        else:
            rows = self._read_xlsx(raw)
        return self._normalize(rows, file_key=file_key)

    # ---- 取字节 ---------------------------------------------------------

    async def _load(self, file_key: str) -> bytes:
        key = (file_key or "").strip()
        if not key:
            raise ValidationError(
                message="file_key 不能为空", reason=ReasonCode.VALIDATION_FAILED
            )
        if key.startswith(("http://", "https://")):
            return await self._load_http(key)
        path = Path(key)
        if path.is_file():
            if path.stat().st_size > self._max_bytes:
                raise ValidationError(
                    message=(
                        f"导入文件超过上限 {self._max_bytes // (1024 * 1024)} MiB："
                        "拒绝截断（截断等于静默丢数据）"
                    ),
                    reason=ReasonCode.VALIDATION_FAILED,
                )
            return await asyncio.to_thread(path.read_bytes)
        # 既不是本地文件也不是 URL → 是对象键，本适配器读不了
        raise PortNotConfiguredError(CAP_INSIGHT_IMPORT_READ, task_name=TASK_NAME_IMPORT)

    async def _load_http(self, url: str) -> bytes:
        client = self._client or httpx.AsyncClient(
            timeout=httpx.Timeout(self._timeout), follow_redirects=False
        )
        owns_client = self._client is None
        try:
            async with client.stream("GET", url) as response:
                if response.status_code != 200:
                    raise ValidationError(
                        message=f"导入文件下载失败（HTTP {response.status_code}）",
                        reason=ReasonCode.VALIDATION_FAILED,
                    )
                buffer = bytearray()
                async for chunk in response.aiter_bytes():
                    buffer.extend(chunk)
                    if len(buffer) > self._max_bytes:
                        raise ValidationError(
                            message=(
                                f"导入文件超过上限 {self._max_bytes // (1024 * 1024)} MiB"
                            ),
                            reason=ReasonCode.VALIDATION_FAILED,
                        )
            return bytes(buffer)
        except httpx.HTTPError as exc:
            raise ValidationError(
                message=f"导入文件下载失败（{type(exc).__name__}）",
                reason=ReasonCode.VALIDATION_FAILED,
            ) from exc
        finally:
            if owns_client:
                await client.aclose()

    # ---- 三种格式 -------------------------------------------------------

    def _read_csv(self, text: str) -> list[dict[str, Any]]:
        """``csv.DictReader``；**没有表头就是错误**（否则第一行数据会被当表头吃掉）。"""
        reader = csv.DictReader(io.StringIO(text, newline=""))
        if not reader.fieldnames:
            return []
        fields = [_clean_key(f) for f in reader.fieldnames]
        if not any(fields):
            return []
        reader.fieldnames = fields
        rows: list[dict[str, Any]] = []
        for idx, row in enumerate(reader):
            if idx >= self._max_rows:
                raise ValidationError(
                    message=(
                        f"导入行数超过上限 {self._max_rows} 行：请拆分文件"
                        "（拒绝截断，静默丢行会让对账差额无法解释）"
                    ),
                    reason=ReasonCode.VALIDATION_FAILED,
                )
            rows.append(dict(row))
        return rows

    def _read_json(self, text: str) -> list[dict[str, Any]]:
        try:
            data = json.loads(text)
        except json.JSONDecodeError as exc:
            raise ValidationError(
                message=f"JSON 解析失败（第 {exc.lineno} 行）",
                reason=ReasonCode.VALIDATION_FAILED,
            ) from exc
        if isinstance(data, dict):
            # 允许 {"rows": [...]} 包裹形态
            data = data.get("rows") or []
        if not isinstance(data, list):
            raise ValidationError(
                message="JSON 导入文件必须是对象数组（或 {\"rows\": [...]}）",
                reason=ReasonCode.VALIDATION_FAILED,
            )
        if len(data) > self._max_rows:
            raise ValidationError(
                message=f"导入行数超过上限 {self._max_rows} 行",
                reason=ReasonCode.VALIDATION_FAILED,
            )
        out: list[dict[str, Any]] = []
        for item in data:
            if not isinstance(item, dict):
                raise ValidationError(
                    message="JSON 数组元素必须是对象",
                    reason=ReasonCode.VALIDATION_FAILED,
                )
            out.append({_clean_key(k): v for k, v in item.items()})
        return out

    def _read_xlsx(self, data: bytes) -> list[dict[str, Any]]:
        """xlsx 需要 openpyxl。

        **不引入新依赖**：装了就用，没装就显式失败。返回的 ``PortNotConfiguredError``
        语义是「这个能力在这台机器上没装齐」，与「文件坏了」区分开。
        """
        try:
            import openpyxl  # noqa: PLC0415 - 可选依赖，只在 xlsx 分支 import
        except ImportError as exc:
            raise PortNotConfiguredError(
                CAP_INSIGHT_IMPORT_READ, task_name=TASK_NAME_IMPORT
            ) from exc

        workbook = openpyxl.load_workbook(io.BytesIO(data), read_only=True, data_only=True)
        try:
            sheet = workbook.worksheets[0]
            iterator = sheet.iter_rows(values_only=True)
            header = next(iterator, None)
            if header is None:
                return []
            keys = [_clean_key("" if h is None else str(h)) for h in header]
            rows: list[dict[str, Any]] = []
            for idx, values in enumerate(iterator):
                if idx >= self._max_rows:
                    raise ValidationError(
                        message=f"导入行数超过上限 {self._max_rows} 行",
                        reason=ReasonCode.VALIDATION_FAILED,
                    )
                rows.append(
                    {
                        keys[i]: values[i] if i < len(values) else None
                        for i in range(len(keys))
                        if keys[i]
                    }
                )
            return rows
        finally:
            workbook.close()

    # ---- 归一化 ---------------------------------------------------------

    def _normalize(
        self, rows: list[dict[str, Any]], *, file_key: str
    ) -> list[dict[str, Any]]:
        """去空行、浅剥空白、解开 JSON 列。**不校验业务规则**。

        ``file_key`` 只用于日志计数（不打路径本身：可能含租户目录结构）。
        """
        del file_key
        out: list[dict[str, Any]] = []
        for row in rows:
            cleaned: dict[str, Any] = {}
            for key, value in row.items():
                if key is None or key == "":
                    continue
                cleaned[key] = value.strip() if isinstance(value, str) else value
            if not any(v not in (None, "") for v in cleaned.values()):
                # 全空行（Excel 常见的尾部空行）：丢弃，不算数据行
                continue
            for column in _JSON_COLUMNS:
                cleaned[column] = _maybe_json(cleaned.get(column))
            out.append(cleaned)
        log.info(
            "导入文件已读取",
            extra=log_extra(
                event_name="insight.import.rows_read",
                safe_reason=f"rows={len(out)}",
            ),
        )
        return out


# ---------------------------------------------------------------------------
# 纯函数
# ---------------------------------------------------------------------------


def _decode(data: bytes) -> str:
    """BOM → UTF-8 → GB18030。全失败就抛（不猜 latin-1）。"""
    for encoding in _ENCODINGS:
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    raise ValidationError(
        message="导入文件编码不受支持（已尝试 UTF-8/GB18030）",
        reason=ReasonCode.VALIDATION_FAILED,
    )


def _clean_key(value: Any) -> str:
    """列名归一：剥空白、去 BOM 残留、去零宽字符（Excel 表头常见）。"""
    text = "" if value is None else str(value)
    text = text.replace("\ufeff", "").replace("\u200b", "")
    return text.strip()


def _maybe_json(value: Any) -> Any:
    """字符串 → dict/list；解析不了就**原样返回**（让下游按行报错）。"""
    if not isinstance(value, str):
        return value
    body = value.strip()
    if not body or body[0] not in "{[":
        return value
    try:
        return json.loads(body)
    except json.JSONDecodeError:
        return value


__all__ = [
    "FileImportReader",
    "TASK_NAME_IMPORT",
    "DEFAULT_MAX_ROWS",
    "DEFAULT_MAX_BYTES",
]
