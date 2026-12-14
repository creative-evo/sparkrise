"""asset 侧实现 plan 发布的 `ExportRecordPort`（`PL-08` / `PL-11`）。

## 为什么适配器在 asset、Protocol 在 plan

依赖方向是「使用方声明 Protocol，持有方实现适配器」（与
``AiModelCatalogAdapter`` / ``AccountPointsPort`` 同一套路）：
plan 需要「建/完成/查导出记录」这项能力，于是协议放在
``plan/application/ports``；**权威数据在 asset**，所以实现在这里。
装配点只有一个：``app/ports.py``。

## 自己的 UoW，不借调用方的 session

`AGENTS.md` 禁止跨模块共享 Session/事务。所以每次调用：
``session_scope(self.engine)`` 开自己的事务 → 执行 → commit。
调用方（web 路由 / worker 执行器）手里的 session **不参与**，
它的事务边界只覆盖自己模块的行。

代价与取舍：PL-08 的「建导出记录」与「建 plan run」不在同一事务里。
先建记录再建 run，崩溃时留下一条 ``pending`` 记录（客户端可经 PL-11 看到
它是 pending 且没有文件，不会误判成「导出成功」）；反过来先建 run 再建记录，
run 可能被 worker 先领到而记录还不存在——那会让执行器拿不到 ``record_id``
而必然失败。两害相权，取前者：**多一条可查的孤儿记录，少一次必然失败**。

## 节点解析归 asset

``asset_export_record`` / ``asset_export_file`` 的 ``business_node_id`` 有
复合外键指向 ``asset_business_node(tenant, library, node_id)``。plan 的
``business_node_id`` 只是库级逻辑引用（真库里就是 ``library_id``），
直接写进去会撞外键。所以由适配器解析库根节点；没有根节点说明库没开通，
**显式报错**而不是随便找个节点顶替。
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from sparkrise.common.config.settings import get_settings
from sparkrise.common.contracts.errors import (
    ConflictError,
    NotFoundError,
    ValidationError,
)
from sparkrise.common.db import session_scope
from sparkrise.common.observability.logging import get_logger, log_extra
from sparkrise.common.storage import (
    EXPORT_FILE_BUCKET,
    ObjectStoragePort,
    assert_owns_key,
    build_object_storage,
)
from sparkrise.modules.asset.application.exporting import complete_export
from sparkrise.modules.asset.infrastructure.persistence.artifact_repository import (
    ExportRepository,
)
from sparkrise.modules.asset.infrastructure.persistence.repositories import (
    BusinessNodeRepository,
    ObjectManifestRepository,
)
from sparkrise.modules.plan.application.ports.export_records import ExportRecordView

log = get_logger("asset.export_port")


class AssetExportRecordAdapter:
    """`ExportRecordPort` 的 asset 实现（`PL-08` / `PL-11`）。"""

    def __init__(
        self, engine: Any, *, storage: ObjectStoragePort | None = None
    ) -> None:
        self.engine = engine
        #: 可注入（单测给 ``InMemoryObjectStorage``）；缺省按配置构造
        self._storage = storage

    # ---------------- 内部 ----------------

    def _storage_or_build(self) -> ObjectStoragePort:
        if self._storage is not None:
            return self._storage
        self._storage = build_object_storage(get_settings())
        return self._storage

    async def _node_for(
        self, session: Any, *, tenant_id: str, library_id: str, given: str | None
    ) -> str:
        """解析可写入的 ``business_node_id``。

        调用方给了就用它的——但必须先验证它真的是本库的节点：外键报错
        只会给出 ``Cannot add or update a child row``，运维看不出是哪个字段。
        """
        nodes = BusinessNodeRepository()
        root = await nodes.root_node_id(
            session, tenant_id=tenant_id, library_id=library_id
        )
        if root is None:
            raise ConflictError(
                message=(
                    f"素材库 {library_id} 缺少根业务节点，无法登记导出记录"
                    "（库开通未完成，需先补齐根节点）"
                )
            )
        # 调用方给的必须就是本库根节点；别的形态（子节点/伪造 ID）一律回落到
        # 根节点——外键报错只会说「Cannot add or update a child row」，
        # 运维看不出是哪个字段。
        if given and given == root:
            return given
        return root

    # ---------------- ExportRecordPort ----------------

    async def create_record(
        self,
        *,
        tenant_id: str,
        workspace_id: str,
        library_id: str,
        command_id: str,
        operator: str,
        formats: list[str],
        source_snapshot: dict,
        authorization_snapshot: dict,
        business_node_id: str | None = None,
    ) -> str:
        if not formats:
            raise ValidationError(message="formats 不能为空（导出必须有格式）")
        exports = ExportRepository()
        async with session_scope(self.engine) as db:
            node = await self._node_for(
                db,
                tenant_id=tenant_id,
                library_id=library_id,
                given=business_node_id,
            )
            created = await exports.create_record(
                db,
                tenant_id=tenant_id,
                workspace_id=workspace_id,
                library_id=library_id,
                business_node_id=node,
                command_id=command_id,
                operator=operator,
                formats=list(formats),
                source_snapshot=source_snapshot,
                authorization_snapshot=authorization_snapshot,
                status="pending",
            )
            await db.commit()
        if created.get("idempotent"):
            log.info(
                "导出记录已存在（同 command_id）",
                extra=log_extra(
                    event_name="asset.export.record_reused",
                    operation_id=str(created["record_id"]),
                ),
            )
        return str(created["record_id"])

    async def complete(
        self,
        *,
        tenant_id: str,
        record_id: str,
        file_key: str,
        size_bytes: int,
        mime: str | None = None,
    ) -> ExportRecordView:
        async with session_scope(self.engine) as db:
            record = await ExportRepository().get_record(
                db, tenant_id=tenant_id, record_id=record_id
            )
            if record is None:
                raise NotFoundError(message="导出记录不存在")

            # ``asset_export_file.object_id`` 有外键指向 ``asset_object_manifest``
            # 且 NOT NULL：对象必须先「在清单里」，才能挂到导出记录上。
            #
            # 这一步不能省成 ``object_id=file_key``：清单里不会有
            # ``object_id == 对象键`` 的行（object_id 是自己的主键），
            # 真库会直接 1452 外键失败——导出文件永远登记不上。
            object_id = await ObjectManifestRepository().register(
                db,
                tenant_id=tenant_id,
                workspace_id=str(record["workspace_id"]),
                library_id=str(record["library_id"]),
                bucket_alias=EXPORT_FILE_BUCKET,
                object_key=file_key,
                purpose="export",
                owner_service="asset",
                size_bytes=size_bytes,
                mime=mime,
                status="active",
            )

            await complete_export(
                db,
                tenant_id=tenant_id,
                record_id=record_id,
                file_key=file_key,
                size_bytes=size_bytes,
                object_id=object_id,
            )
            await db.commit()
            view = await self._describe(db, tenant_id=tenant_id, record_id=record_id)
        if view is None:  # 刚写完就读不到 = 数据异常，不能假装成功
            raise ConflictError(
                message=f"导出记录 {record_id} 完成登记后读不回来（数据异常需人工核对）"
            )
        log.info(
            "导出记录已完成",
            extra=log_extra(
                event_name="asset.export.completed",
                operation_id=record_id,
                safe_reason=f"{object_id},{size_bytes}",
            ),
        )
        return view

    async def describe(
        self, *, tenant_id: str, record_id: str
    ) -> ExportRecordView | None:
        async with session_scope(self.engine) as db:
            view = await self._describe(db, tenant_id=tenant_id, record_id=record_id)
            await db.commit()
        return view

    async def find_by_command_id(
        self, *, tenant_id: str, command_id: str
    ) -> ExportRecordView | None:
        async with session_scope(self.engine) as db:
            record = await ExportRepository().get_record_by_command_id(
                db, tenant_id=tenant_id, command_id=command_id
            )
            if record is None:
                await db.commit()
                return None
            view = await self._describe(
                db, tenant_id=tenant_id, record_id=str(record["record_id"])
            )
            await db.commit()
        return view

    # ---------------- 组装视图 ----------------

    async def _describe(
        self, session: Any, *, tenant_id: str, record_id: str
    ) -> ExportRecordView | None:
        exports = ExportRepository()
        record = await exports.get_record(
            session, tenant_id=tenant_id, record_id=record_id
        )
        if record is None:
            return None

        status = str(record["status"])
        file_id = record.get("export_file_id")
        file_row = None
        if file_id:
            file_row = await exports.get_file(
                session, tenant_id=tenant_id, export_file_id=str(file_id)
            )

        url: str | None = None
        expires_at: datetime | None = None
        object_key: str | None = None
        size: int | None = None
        if file_row is not None:
            object_key = str(file_row["file_key"])
            size = int(file_row["size_bytes"])
            # **只有 completed 才签名**：pending/failed 给 URL 等于承诺一个
            # 可能永远不存在的对象（前端会显示"可下载"而点开 404）。
            if status == "completed":
                # 签名前校验归属（`AS-27` 同口径）：键里含 tenant，越权直接 403
                assert_owns_key(
                    object_key=object_key,
                    tenant_id=tenant_id,
                    bucket=EXPORT_FILE_BUCKET,
                )
                signed = await self._storage_or_build().presign_get(
                    bucket=EXPORT_FILE_BUCKET, object_key=object_key
                )
                url = signed.url
                expires_at = signed.expires_at

        return ExportRecordView(
            record_id=record_id,
            status=status,
            formats=tuple(str(f) for f in (record.get("formats") or [])),
            export_file_id=None if file_id is None else str(file_id),
            object_key=object_key,
            size_bytes=size,
            download_url=url,
            download_expires_at=expires_at,
            revision=int(record.get("revision") or 1),
            updated_at=record.get("updated_at"),
            source_snapshot=dict(record.get("source_snapshot") or {}),
        )


__all__ = ["AssetExportRecordAdapter"]
