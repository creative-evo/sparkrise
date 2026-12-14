"""导出执行（`UE-export-01`）。

## 这一段解决什么

`UE-export-01` 记的是：AS-28 `POST /export-requests` 只建一条
``status='pending'`` 的记录就返回 202，但——

- 没有任何代码把记录推进到 ``completed``（全仓无 `UPDATE asset_export_record`）
- `ExportRepository.create_file()` 生产零调用
- 客户端拿到的 ``record_id`` 无法查询进度（契约里没有 GET 接口）

结果：**受理即静默丢失**。客户端等到超时也拿不到文件，而且无从判断
「是还没跑完」还是「根本不会跑」。

本模块补的是执行的那一半：给定一条 pending 导出记录与**已生成好的文件**，
在同一个事务里登记 `asset_export_file` 并 CAS 推进记录到 `completed`。

## 为什么只做「登记」不做「渲染」

导出文件的**生成方式**没有产品口径：
- 走自建渲染器（ffmpeg / Pillow / 文档转换）→ 等于引入一条新的媒体处理流水线
- 走薄闭环（外部生成 + 登记 + 签发下载）→ 只做登记与签名

当前选后者：`asset_export_policy`（CFG-019）里有格式白名单与大小上限，
但没有任何渲染实现。**把"登记"这一段先做对**，渲染器将来接进来时只需
调用本模块——不必重写状态机。

这与退款 ③′ 的分层方式一致：**能闭合的段先闭合，闭不了的段明确留边界**。

## 幂等与并发

`mark_completed` 用 CAS（只在 `status='pending'` 时成立）：两个执行器同时跑
同一条记录时，后来者抛 409 而不是覆盖。`create_file` 按
``(tenant, object_id, biz_type, biz_id, format)`` 去重。
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

from sparkrise.common.contracts.errors import (
    ConflictError,
    NotFoundError,
    ReasonCode,
    ValidationError,
)
from sparkrise.modules.asset.infrastructure.persistence.artifact_repository import (
    ExportRepository,
)

#: 导出文件默认有效期（`26` 未规定具体时长，取 7 天与产物 retention 对齐前的保守值）。
DEFAULT_EXPORT_TTL = timedelta(days=7)


async def complete_export(
    session: Any,
    *,
    tenant_id: str,
    record_id: str,
    file_key: str,
    size_bytes: int,
    ai_label: bool = False,
    license_snapshot: dict | None = None,
    expires_at: datetime | None = None,
    object_id: str | None = None,
) -> dict:
    """把一条 ``pending`` 导出记录推进到 ``completed`` 并登记文件。

    ``file_key`` 是**已经在对象存储里存在的键**（外部渲染器产出，或将来
    自建渲染器的输出）。本函数不生成文件，只登记「它属于哪条导出记录」。

    返回：``{"record_id", "status", "export_file_id", "idempotent"}``。

    ## ``object_id``：对象清单标识（`asset_export_file.object_id` 的外键）

    ``asset_export_file`` 的 ``(tenant_id, object_id)`` 有外键指向
    ``asset_object_manifest``，且该列 **NOT NULL**。所以「把对象挂到导出记录上」
    之前必须先在清单里有一条同名对象。

    - 传入 ``object_id``：用调用方登记好的清单行（生产路径）
    - 缺省：沿用历史行为，把 ``file_key`` 当 ``object_id``

    历史行为只在「清单里恰好有一条 ``object_id == file_key`` 的行」时成立，
    真库几乎不可能；保留它只是为了不改既有用例的语义。**新调用方都应传**。

    ## 为什么必须校验记录状态与归属

    - 记录必须存在且属于同一租户（`get_record` 带 tenant 条件）
    - 记录必须是 ``pending``：`completed` 重复调用走幂等出口，
      `failed` 不允许被"救活"（那说明有人手工干预了，应走人工而不是自动重试）
    """
    exports = ExportRepository()

    record = await exports.get_record(session, tenant_id=tenant_id, record_id=record_id)
    if record is None:
        raise NotFoundError(message="导出记录不存在")

    status = str(record["status"])

    # 幂等出口：已完成且已经挂着文件
    if status == "completed":
        existing = record.get("export_file_id")
        if not existing:
            raise ConflictError(
                message="导出记录已是 completed 但缺少 export_file_id，数据异常需人工核对"
            )
        return {
            "record_id": record_id,
            "status": "completed",
            "export_file_id": str(existing),
            "idempotent": True,
        }

    if status != "pending":
        # failed / cancelled 不允许自动重跑：说明有人干预过，需人工确认
        raise ConflictError(
            message=f"导出记录当前状态为 {status}，只有 pending 可执行"
        )

    if size_bytes < 0:
        raise ValidationError(
            message="size_bytes 不能为负", reason=ReasonCode.VALIDATION_FAILED
        )
    if not file_key.strip():
        raise ValidationError(
            message="file_key 不能为空（导出文件必须已上传到对象存储）",
            reason=ReasonCode.VALIDATION_FAILED,
        )

    formats = record.get("formats") or []
    # 一条导出记录对应一个主格式（`formats` 是申请时允许多选的列表，
    # 执行器按第一个格式产出主文件；其余格式若需要应各建一条记录）
    fmt = str(formats[0]) if formats else "bin"

    try:
        file_id = await exports.create_file(
            session,
            tenant_id=tenant_id,
            workspace_id=str(record["workspace_id"]),
            library_id=str(record["library_id"]),
            business_node_id=str(record["business_node_id"]),
            object_id=object_id or file_key,
            file_key=file_key,
            biz_type="export_record",
            biz_id=record_id,
            format=fmt,
            source_service="asset",
            source_revision=int(record["revision"]),
            size_bytes=size_bytes,
            ai_label=ai_label,
            license_snapshot=license_snapshot,
            expires_at=expires_at or (datetime.now(UTC) + DEFAULT_EXPORT_TTL),
        )
    except Exception as exc:  # noqa: BLE001
        # 登记失败也必须把记录标成 failed——否则它永远挂 pending，
        # 用户分不清「还没跑」与「跑了但失败」
        try:
            await exports.mark_failed(
                session,
                tenant_id=tenant_id,
                record_id=record_id,
                expected_revision=int(record["revision"]),
            )
        finally:
            raise ConflictError(
                message=f"导出文件登记失败：{type(exc).__name__}"
            ) from exc

    await exports.mark_completed(
        session,
        tenant_id=tenant_id,
        record_id=record_id,
        export_file_id=file_id,
        expected_revision=int(record["revision"]),
    )

    return {
        "record_id": record_id,
        "status": "completed",
        "export_file_id": str(file_id),
        "idempotent": False,
    }
