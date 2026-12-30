"""asset 模块领域实体（素材库 / 素材主档 / 素材版本）。

依据：
- `26` DBT-031：``asset_library``（素材库与界面项目）
- `26` DBT-016：``asset_asset``（素材主档，含 ``current_version_id`` 指针）
- `26` DBT-019：``asset_asset_version``（**不可变版本**）

## 三条来自 `26` 的硬约束

1. **版本不可变**（§2.1「不可变账单/事件/费用/回执的载荷不更新」）
   ``asset_asset_version`` 一行插入后不再改载荷；改内容 = 插新版本。

2. **指针后置**（§2.3「素材→当前版本先允许 NULL，
   先插主记录、插版本、再更新指针」）
   ``asset.current_version_id`` 先 NULL → 插版本 → 更新指针，同一事务内提交。

3. **软删除**（``deleted_at`` 而非物理删除）
   主档删除不删版本（版本可能被其它引用持有）。

## 为什么实体不用 ORM

与 account 一致：domain 纯 dataclass，仓储用显式 SQL。
好处是 domain 可纯单测、SQL 集中在 infrastructure 便于审「是否跨模块」。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum


class LibraryStatus(StrEnum):
    """``asset_library.status`` 允许值（DDL 默认 ``enabled``）。"""

    ENABLED = "enabled"
    DISABLED = "disabled"


class AssetStatus(StrEnum):
    """``asset_asset.status`` 允许值（DDL 默认 ``pending``）。

    真实枚举以 DB 为准；这里覆盖已确认的值，未确认的用 ``UNKNOWN`` 兜底
    以便读取历史数据时不抛异常。

    ``DELETING`` 是**清理意图态**（不是新表新列）：``AS-13`` ``purge`` 与
    清空回收站把素材对象的清单标 ``deleting`` 时，素材主档也置成它。
    列是 ``VARCHAR(32)``（`db/ddl-DB-02.sql:629`）不是 ENUM，加值不用改 DDL；
    它同时是「回收站视图不再列这一行」的判据（已下清理指令、不可恢复）。
    """

    PENDING = "pending"
    READY = "ready"
    FAILED = "failed"
    DELETED = "deleted"
    #: 已标记清理（对象清单已进 ``deleting``，等运维 GC）
    DELETING = "deleting"
    UNKNOWN = "unknown"

    @classmethod
    def _missing_(cls, value: object) -> AssetStatus:
        """未知值不抛异常——历史数据可能有新状态。

        **静默降级为 UNKNOWN 而不是报错**：报错会让整个列表查询失败，
        而降级只是该条状态未知。但要记日志（由仓储层做）。
        """
        return cls.UNKNOWN


class RightsStatus(StrEnum):
    """``asset_asset.rights_status``（NOT NULL，无默认，应用必须显式写）。

    `26` 唯一字段源允许值：``pending`` / ``valid`` / ``revoked`` / ``expired``。
    历史代码值 ``unknown``/``cleared``/``restricted`` 已归一（见 ``_missing_``）。
    """

    PENDING = "pending"
    VALID = "valid"
    REVOKED = "revoked"
    EXPIRED = "expired"

    @classmethod
    def _missing_(cls, value: object) -> RightsStatus:
        """历史值归一：unknown→pending、cleared→valid、restricted→revoked。

        兼容存量行，读路径不因旧枚举值崩掉。
        """
        legacy = {
            "unknown": cls.PENDING,
            "cleared": cls.VALID,
            "restricted": cls.REVOKED,
        }
        return legacy.get(value, cls.PENDING)


@dataclass(frozen=True, slots=True)
class Library:
    """素材库（`26` DBT-031）。

    ``active_name`` 是归一后的唯一名（`26` §2.1：NFKC + 去空白 + casefold），
    ``library_name`` 保留原显示值。软删除时 ``active_name`` 置 NULL
    以释放唯一键（否则删了也建不了同名库）。
    """

    tenant_id: str
    workspace_id: str
    library_id: str
    library_name: str
    status: LibraryStatus
    created_at: datetime
    updated_at: datetime
    revision: int
    description: str | None = None
    deleted_at: datetime | None = None
    active_name: str | None = None

    @property
    def is_deleted(self) -> bool:
        return self.deleted_at is not None


@dataclass(frozen=True, slots=True)
class Asset:
    """素材主档（`26` DBT-016）。

    ``current_version_id`` 是**指针**：新素材先 NULL，插版本后回填
    （`26` §2.3）。读取时若为 NULL 说明「尚未完成首次上传」。
    """

    tenant_id: str
    workspace_id: str
    asset_id: str
    library_id: str
    asset_type: str
    file_key: str
    sha256: bytes
    size_bytes: int
    status: AssetStatus
    version: int
    uploader: str
    rights_status: RightsStatus
    business_node_id: str
    created_at: datetime
    updated_at: datetime
    revision: int
    category_id: str | None = None
    duration_sec: float = 0.0
    tags: tuple[str, ...] = ()
    ai_tags: tuple[str, ...] = ()
    license: str | None = None
    auth_expire: datetime | None = None
    channels: tuple[str, ...] = ()
    commercial: bool = True
    angles_3d: tuple[str, ...] = ()
    project_tags: tuple[str, ...] = ()
    degraded: bool = False
    error_code: str | None = None
    deleted_at: datetime | None = None
    current_version_id: str | None = None

    @property
    def is_deleted(self) -> bool:
        return self.deleted_at is not None

    @property
    def has_version(self) -> bool:
        return self.current_version_id is not None


@dataclass(frozen=True, slots=True)
class AssetVersion:
    """素材版本（`26` DBT-019）。

    **不可变**：``version_no`` 在同一 asset 内从 1 递增；载荷（``file_key``/
    ``sha256``/``size_bytes``/``mime``）插入后不再修改。
    """

    tenant_id: str
    workspace_id: str
    library_id: str
    version_id: str
    asset_id: str
    version_no: int
    file_key: str
    sha256: bytes
    size_bytes: int
    operator: str
    object_id: str
    mime: str
    source_revision: int
    business_node_id: str
    created_at: datetime
    updated_at: datetime
    revision: int
    note: str | None = None
    license_snapshot: dict | None = None
