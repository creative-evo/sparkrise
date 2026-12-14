"""plan 导出产物的**渲染器**（`PL-08`）。

## 为什么手写 OOXML 而不是引 python-docx / openpyxl

`.docx` / `.xlsx` 都是「ZIP + 若干 XML part」的 OOXML 包，最小可打开集合各自
只有 4-5 个 part。为一次「把计划与内容项列成文档/表格」引入两个第三方库
（各自带一套自己的依赖与版本约束），代价是**生产镜像体积 + 供应链面**，
换来的是我们并不需要的排版能力（样式表/图表/宏）。

所以这里只写必要 part，全部用 stdlib ``zipfile`` + ``xml.sax.saxutils.escape``。
产物是**真文件**：Word / Excel / LibreOffice 都能打开，且断言在测试里
（见 ``tests/unit/test_plan_export.py`` 的 zip 结构校验），不是「写了几个字节就算」。

## 为什么渲染器是纯函数

``render_export(fmt, ...) -> (bytes, content_type, ext)`` 不碰 DB、不碰
对象存储、不读配置。执行器负责「读库 + 上传 + 回写状态」，渲染只有
「数据 → 字节」这一步，因此可以脱离 MySQL/MinIO 全量测。

## 未支持格式为什么要抛

`PL-08` 的请求白名单是 ``docx|xlsx|pdf|mp4|zip``（`plans.py` 的
``ExportRequest``）。本仓**只有** docx/xlsx 的渲染实现：pdf 需要字体嵌入、
mp4 需要渲染流水线、zip 只是容器（里面放什么没有产品口径）。没实现的格式
必须**显式失败**——静默产出空文件或改扩展名都是在骗用户「导出成功了」。
执行器把异常交给 ``run_dispatch`` 的 ``retry_or_dead``，重试用尽后 run 落
``dead``，运维 grep 得到「这个格式还没有渲染器」，而不是一个打不开的附件。
"""

from __future__ import annotations

import io
import zipfile
from typing import Any
from xml.sax.saxutils import escape

#: 支持的格式 → (扩展名, 内容类型)。**白名单在这里收口**。
SUPPORTED_FORMATS: dict[str, tuple[str, str]] = {
    "docx": (
        "docx",
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ),
    "xlsx": (
        "xlsx",
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    ),
}

_CONTENT_TYPES_DOCX = (
    '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
    '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
    '<Default Extension="rels"'
    ' ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
    '<Default Extension="xml" ContentType="application/xml"/>'
    '<Override PartName="/word/document.xml" ContentType="application/vnd'
    '.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
    "</Types>"
)

_CONTENT_TYPES_XLSX = (
    '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
    '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
    '<Default Extension="rels"'
    ' ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
    '<Default Extension="xml" ContentType="application/xml"/>'
    '<Override PartName="/xl/workbook.xml" ContentType="application/vnd'
    '.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
    '<Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd'
    '.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
    "</Types>"
)

_ROOT_RELS_DOCX = (
    '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
    '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/'
    'relationships">'
    '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/'
    'officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/>'
    "</Relationships>"
)

_ROOT_RELS_XLSX = (
    '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
    '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/'
    'relationships">'
    '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/'
    'officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/>'
    "</Relationships>"
)

_WORKBOOK_XLSX = (
    '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
    '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"'
    ' xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
    '<sheets><sheet name="Plan" sheetId="1" r:id="rId1"/></sheets>'
    "</workbook>"
)

_WORKBOOK_RELS_XLSX = (
    '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
    '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/'
    'relationships">'
    '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/'
    'officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/>'
    "</Relationships>"
)


def _zip(parts: dict[str, str]) -> bytes:
    """把 ``{part 路径: XML 文本}`` 打成 OOXML 包。

    ``ZIP_DEFLATED`` + 固定 ``date_time``：同样的输入产出**同样的字节**，
    测试可以比对两次渲染的一致性（导出重试不该产生「内容相同但哈希不同」的
    产物）。
    """
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for name, text in parts.items():
            info = zipfile.ZipInfo(name, date_time=(2026, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            zf.writestr(info, text.encode("utf-8"))
    return buf.getvalue()


def _docx_paragraph(text: str, *, bold: bool = False) -> str:
    run_props = "<w:rPr><w:b/></w:rPr>" if bold else ""
    return (
        "<w:p><w:r>"
        f"{run_props}"
        f'<w:t xml:space="preserve">{escape(text)}</w:t>'
        "</w:r></w:p>"
    )


def render_docx(
    *,
    plan: dict[str, Any],
    items: list[dict[str, Any]],
    title: str,
) -> bytes:
    """计划 + 内容项 → ``.docx`` 字节。"""
    body: list[str] = [_docx_paragraph(title, bold=True)]
    body.append(_docx_paragraph(f"计划周期：{plan.get('plan_period') or '-'}"))
    body.append(_docx_paragraph(f"目标人群：{plan.get('audience') or '-'}"))
    body.append(_docx_paragraph(f"产品阶段：{plan.get('product_stage') or '-'}"))
    body.append(_docx_paragraph(f"计划状态：{plan.get('status') or '-'}"))
    body.append(_docx_paragraph(""))
    body.append(_docx_paragraph(f"内容条目（{len(items)} 条）", bold=True))
    for item in items:
        schedule = item.get("schedule_date")
        body.append(
            _docx_paragraph(
                f"[{schedule or '-'}] {item.get('title') or '(无标题)'}"
                f" · {item.get('content_type') or '-'}"
                f" · {item.get('status') or '-'}"
            )
        )
    document = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/'
        '2006/main"><w:body>'
        + "".join(body)
        + "<w:sectPr/></w:body></w:document>"
    )
    return _zip(
        {
            "[Content_Types].xml": _CONTENT_TYPES_DOCX,
            "_rels/.rels": _ROOT_RELS_DOCX,
            "word/document.xml": document,
        }
    )


def _column_name(index: int) -> str:
    """0 → ``A``、25 → ``Z``、26 → ``AA``。"""
    name = ""
    n = index
    while True:
        name = chr(ord("A") + n % 26) + name
        n = n // 26 - 1
        if n < 0:
            return name


def _sheet_row(row_no: int, values: list[Any]) -> str:
    cells = []
    for col, value in enumerate(values):
        ref = f"{_column_name(col)}{row_no}"
        text = "" if value is None else str(value)
        cells.append(
            f'<c r="{ref}" t="inlineStr"><is>'
            f'<t xml:space="preserve">{escape(text)}</t></is></c>'
        )
    return f'<row r="{row_no}">' + "".join(cells) + "</row>"


def render_xlsx(
    *,
    plan: dict[str, Any],
    items: list[dict[str, Any]],
    title: str,
) -> bytes:
    """计划 + 内容项 → ``.xlsx`` 字节（单表，inline string，无共享字符串表）。"""
    rows: list[str] = [
        _sheet_row(1, [title]),
        _sheet_row(2, ["计划周期", plan.get("plan_period") or ""]),
        _sheet_row(3, ["目标人群", plan.get("audience") or ""]),
        _sheet_row(4, ["产品阶段", plan.get("product_stage") or ""]),
        _sheet_row(5, ["计划状态", plan.get("status") or ""]),
        _sheet_row(6, []),
        _sheet_row(
            7,
            [
                "排期",
                "内容类型",
                "标题",
                "状态",
                "内容项ID",
                "需重新确认",
            ],
        ),
    ]
    row_no = 8
    for item in items:
        rows.append(
            _sheet_row(
                row_no,
                [
                    item.get("schedule_date") or "",
                    item.get("content_type") or "",
                    item.get("title") or "",
                    item.get("status") or "",
                    item.get("content_id") or "",
                    "是" if int(item.get("requires_reconfirmation") or 0) else "否",
                ],
            )
        )
        row_no += 1

    sheet = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        "<sheetData>" + "".join(rows) + "</sheetData></worksheet>"
    )
    return _zip(
        {
            "[Content_Types].xml": _CONTENT_TYPES_XLSX,
            "_rels/.rels": _ROOT_RELS_XLSX,
            "xl/workbook.xml": _WORKBOOK_XLSX,
            "xl/_rels/workbook.xml.rels": _WORKBOOK_RELS_XLSX,
            "xl/worksheets/sheet1.xml": sheet,
        }
    )


def render_export(
    *,
    export_format: str,
    plan: dict[str, Any],
    items: list[dict[str, Any]],
    title: str,
) -> tuple[bytes, str, str]:
    """按 ``export_format`` 渲染，返回 ``(字节, 内容类型, 扩展名)``。

    不支持的格式**抛 ValueError**（见模块 docstring：不静默产出空文件）。
    """
    fmt = export_format.strip().lower()
    spec = SUPPORTED_FORMATS.get(fmt)
    if spec is None:
        raise ValueError(
            f"导出格式 {export_format!r} 还没有渲染器（已支持 "
            f"{sorted(SUPPORTED_FORMATS)}）；不产出空文件冒充成功"
        )
    ext, content_type = spec
    if fmt == "docx":
        body = render_docx(plan=plan, items=items, title=title)
    else:
        body = render_xlsx(plan=plan, items=items, title=title)
    return body, content_type, ext


__all__ = ["SUPPORTED_FORMATS", "render_docx", "render_export", "render_xlsx"]
