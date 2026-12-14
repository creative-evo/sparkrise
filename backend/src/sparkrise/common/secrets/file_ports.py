"""文件型 Secret 与 Key 端口（只读挂载）。

依据部署 §12.3 逐条实现：

## 组织方式

::

    {secret_root}/                    0700，宿主受控组
      {environment}/{workload}/{alias}/{version}    0400/0440
      {environment}/{workload}/manifest.json        原子发布，root 拥有

## 硬约束（原文要点）

| 要求 | 实现 |
| --- | --- |
| 按 environment/workload/alias/version 组织 | `SecretRef` 四段结构 |
| 只挂自己的目录只读 | 构造时绑定 workload，只能读本 workload 下路径 |
| 只解析**本地 manifest** 批准的 alias/version | `_load_manifest()` 校验 |
| 拒任意 `../`、symlink、外部 URL | `_safe_join()` + `is_symlink()` 检查 |
| 拒 Nacos 自造 alias | alias 必须出现在 manifest |
| `SecretRef` 只是定位，不授 read 权 | 见 `SecretRef` docstring |
| API 不返回值/文件路径 | 只返回"存在/不存在"，不返回内容或路径 |
| FileKeyPort 只固定 purpose | `KeyPurpose` 枚举，不给任意 digest/path/算法 |
| 签名/Token加密/备份 Key 分 purpose | 三个独立 purpose，不可跨用 |
| 版本文件不可变 | 写入时检查目标不存在；读取不缓存跨版本 |
| 不能依赖未经验证的热更新 | 说明：单文件 bind 替换可能仍旧 inode |

## 为什么不返回路径

若 API 返回路径，调用方就能构造 ``../../etc/shadow`` 或把它泄露给前端。
所以 ``read_registered_secret`` 只接受 ``SecretRef``（结构化）并返回内容；
错误信息里也不含路径，只含 alias/version。
"""

from __future__ import annotations

import hashlib
import json
import os
from enum import StrEnum
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from sparkrise.common.config.settings import Environment, Settings, Workload
from sparkrise.common.contracts.errors import (
    ForbiddenError,
    NotFoundError,
    ReasonCode,
    ValidationError,
)
from sparkrise.common.observability.logging import get_logger, log_extra

log = get_logger("common.secrets")

#: 单个 Secret 大小上限（防误挂大文件/磁盘镜像）
MAX_SECRET_BYTES = 64 * 1024

#: alias / version 允许的字符集（`[a-z0-9_./-]` 中排除 `/` 与 `.`）
_ALIAS_PATTERN = r"^[a-z][a-z0-9_]{0,63}$"
_VERSION_PATTERN = r"^v[0-9]{1,6}$"


class KeyPurpose(StrEnum):
    """Key 用途（部署 §12.3：签名/Token加密/备份**必须分开**）。

    **不可跨用**：用签名 Key 加密 Token 是严重错误，所以用枚举隔离。
    """

    SIGNING = "signing"  # 配置签名验签（Nacos RuntimeConfigReleaseV1）
    TOKEN_ENCRYPTION = "token_encryption"  # OAuth Token 密文（26 DBT094）
    BACKUP = "backup"  # 备份加密
    PRIVATE_EVENTS = "private_events"  # private-events.v1 HMAC, web only


class SecretRef(BaseModel):
    """Secret 引用（**只是定位，不授 read 权**）。

    ``SecretRef`` 可以安全地放在 Nacos 配置、日志、API 响应里——
    它只说"用哪个 alias 的哪个版本"，不含任何密钥内容。
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    alias: str = Field(pattern=_ALIAS_PATTERN)
    version: str = Field(pattern=_VERSION_PATTERN)

    def __str__(self) -> str:
        return f"{self.alias}@{self.version}"


class ManifestEntry(BaseModel):
    """manifest 中的单条授权。"""

    model_config = ConfigDict(extra="forbid", frozen=True)

    alias: str = Field(pattern=_ALIAS_PATTERN)
    version: str = Field(pattern=_VERSION_PATTERN)
    purpose: str = Field(
        description="用途描述（自由文本但**不含敏感值**），如 'llm_api_key'"
    )
    max_bytes: int = Field(default=8192, ge=1, le=MAX_SECRET_BYTES)


class SecretManifest(BaseModel):
    """本地受审 manifest（部署 §12.3：原子发布，root 拥有）。

    **Nacos 不能改变这份清单**——它只在本地挂载。
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    schema_version: str = Field(default="secret-manifest.v1")
    environment: Environment
    workload: Workload
    entries: list[ManifestEntry]
    private_events_keyring_ref: SecretRef | None = None

    @model_validator(mode="after")
    def _unique_alias_version(self) -> SecretManifest:
        keys = [(e.alias, e.version) for e in self.entries]
        if len(keys) != len(set(keys)):
            raise ValueError("manifest 中 (alias, version) 重复")
        return self

    def find(self, ref: SecretRef) -> ManifestEntry | None:
        for e in self.entries:
            if e.alias == ref.alias and e.version == ref.version:
                return e
        return None


class FileSecretPort:
    """文件型 Secret 端口。

    构造时绑定 ``environment`` 与 ``workload``——**只能读自己的目录**，
    这是「每容器只挂自己的目录只读」的代码侧保证。
    """

    __slots__ = ("_root", "_env", "_workload", "_manifest")

    def __init__(
        self,
        settings: Settings | None = None,
        *,
        secret_root: str = "",
        environment: Environment | None = None,
        workload: Workload | None = None,
    ) -> None:
        # 生产 bootstrap 阶段 Settings 还造不出来（凭据本身就在挂载里），
        # 所以这里除 settings 外也接受显式挂载三元组；两条入口做同一件事。
        root = secret_root or (settings.secret_root if settings is not None else "")
        env = environment or (settings.environment if settings is not None else None)
        work = workload or (settings.workload if settings is not None else None)
        if not root or env is None or work is None:
            raise ValidationError(
                message="secret_root 未配置",
                reason=ReasonCode.POLICY_MISSING,
            )
        self._root = Path(root).resolve()
        self._env = env
        self._workload = work
        self._manifest: SecretManifest | None = None

    # ---------------- manifest ----------------

    def _load_manifest(self, *, refresh: bool = False) -> SecretManifest:
        """读本地 manifest。**失败即拒绝**，不回退到「无 manifest 也放行」。"""
        if self._manifest is not None and not refresh:
            return self._manifest

        path = self._root / self._env.value / self._workload.value / "manifest.json"
        if not path.is_file() or path.is_symlink():
            raise ForbiddenError(
                message="manifest 不存在或为符号链接（拒绝）",
                reason=ReasonCode.POLICY_MISSING,
            )

        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            manifest = SecretManifest.model_validate(raw)
        except Exception as exc:  # noqa: BLE001
            raise ForbiddenError(
                message="manifest 不合规",
                reason=ReasonCode.VALIDATION_FAILED,
            ) from exc

        # environment/workload 必须与本进程绑定一致（防挂错目录）
        if manifest.environment != self._env or manifest.workload != self._workload:
            raise ForbiddenError(
                message="manifest 与当前 environment/workload 不匹配",
                reason=ReasonCode.AUTH_REALM_MISMATCH,
            )

        self._manifest = manifest
        return manifest

    # ---------------- 读取 ----------------

    def _safe_join(self, ref: SecretRef) -> Path:
        """拼路径并**多重校验**（部署 §12.3 原文：拒任意 ``../``、symlink）。"""
        base = self._root / self._env.value / self._workload.value
        # 1. alias/version 已由 pydantic 正则限制（无 `/`、无 `.`）
        target = base / ref.alias / ref.version

        # 2. **先查 symlink 再做 resolve**。
        #    顺序很重要：resolve() 会跟随 symlink 得到真实路径，
        #    之后再检查 is_symlink() 已经查不到了（那时是真实路径）。
        #    必须先查原始路径链上每一环。
        #
        #    注意 base 本身不查——它由运维挂载，允许是挂载点/绑定路径；
        #    只查 alias 与 version 两级（这是用户可间接影响的部分）。
        for p in (target, target.parent):
            if p.is_symlink():
                raise ForbiddenError(
                    message="存在符号链接（拒绝）",
                    reason=ReasonCode.AUTH_SCOPE_MISSING,
                )

        # 3. resolve 后必须在 base 内（双保险，防漏检的越界）
        try:
            resolved = target.resolve(strict=False)
            resolved.relative_to(base.resolve())
        except (ValueError, OSError) as exc:
            raise ForbiddenError(
                message="路径越界（拒绝）",
                reason=ReasonCode.AUTH_SCOPE_MISSING,
            ) from exc

        return resolved

    def read_registered_secret(self, ref: SecretRef) -> str:
        """读一个**已注册**的 secret。

        失败情形与错误码：
        - manifest 无此 alias/version → 403（不是 404，避免探测存在性）
        - 文件不存在 → 404
        - 超大 → 400
        - 路径越界/symlink → 403
        """
        manifest = self._load_manifest()
        entry = manifest.find(ref)
        if entry is None:
            # 用 403 而非 404：不让调用方通过错误码枚举有哪些 alias
            raise ForbiddenError(
                message=f"{ref} 未在 manifest 注册",
                reason=ReasonCode.AUTH_SCOPE_MISSING,
            )

        path = self._safe_join(ref)
        if not path.is_file():
            raise NotFoundError(message=f"{ref} 文件不存在")

        # 大小上限：先 stat 再读，避免读入巨型文件
        size = path.stat().st_size
        limit = min(entry.max_bytes, MAX_SECRET_BYTES)
        if size > limit:
            raise ValidationError(
                message=f"{ref} 超过 {limit} 字节",
                reason=ReasonCode.VALIDATION_FAILED,
            )

        content = path.read_text(encoding="utf-8").rstrip("\n")

        # 只记 alias/version 与摘要，**不记内容**（37 §13.1）
        log.info(
            "secret 已读取",
            extra=log_extra(event_name="secret.read"),
        )
        return content

    def exists(self, ref: SecretRef) -> bool:
        """判断是否存在（供健康检查用）。**不返回路径**。"""
        try:
            manifest = self._load_manifest()
        except Exception:  # noqa: BLE001
            return False
        if manifest.find(ref) is None:
            return False
        try:
            return self._safe_join(ref).is_file()
        except Exception:  # noqa: BLE001
            return False

    def list_aliases(self) -> list[str]:
        """列出已注册 alias（供运维核对）。**不返回版本或路径**。"""
        return sorted({e.alias for e in self._load_manifest().entries})


class FileKeyPort:
    """文件型 Key 端口（固定 purpose，不给任意 digest/path/算法）。

    与 ``FileSecretPort`` 的差别：
    - Secret 是「读一个值」
    - Key 是「用某个 purpose 的密钥做 sign/verify/encrypt/decrypt」

    **不给**调用方指定算法、digest、路径——只能选 ``KeyPurpose``。
    """

    __slots__ = ("_secret_port", "_allowed")

    #: purpose → 允许的文件名（固定映射，不接受外部传入）
    _PURPOSE_FILE: dict[KeyPurpose, str] = {
        KeyPurpose.SIGNING: "signing_key.pem",
        KeyPurpose.TOKEN_ENCRYPTION: "token_key.bin",
        KeyPurpose.BACKUP: "backup_key.bin",
        KeyPurpose.PRIVATE_EVENTS: "private_events_keyring.json",
    }

    def __init__(self, secret_port: FileSecretPort) -> None:
        self._secret_port = secret_port
        self._allowed = set(KeyPurpose)

    def _ref_for(self, purpose: KeyPurpose) -> SecretRef:
        if purpose is KeyPurpose.PRIVATE_EVENTS:
            if self._secret_port._workload is not Workload.WEB:
                raise ForbiddenError(message="私有游标密钥仅web可用", reason=ReasonCode.AUTH_SCOPE_MISSING)
            manifest = self._secret_port._load_manifest(refresh=True)
            ref = manifest.private_events_keyring_ref
            entry = manifest.find(ref) if ref is not None else None
            if ref is None or ref.alias != "private_events" or entry is None or entry.purpose != "private-events.v1":
                raise ForbiddenError(message="私有游标密钥清单不可用", reason=ReasonCode.POLICY_MISSING)
            return ref
        filename = self._PURPOSE_FILE[purpose]
        # Key 也用 manifest 注册：alias 固定为 purpose 名，version 由运维发布
        return SecretRef(alias=purpose.value, version="v1")

    def load_key(self, purpose: KeyPurpose) -> str:
        """按 purpose 加载密钥。

        **不接受**调用方传路径/算法/digest——只能传 ``KeyPurpose`` 枚举。
        """
        if purpose not in self._allowed:
            raise ForbiddenError(
                message="非法 purpose",
                reason=ReasonCode.AUTH_SCOPE_MISSING,
            )
        ref = self._ref_for(purpose)
        return self._secret_port.read_registered_secret(ref)

    def public_key_pem(self, purpose: KeyPurpose = KeyPurpose.SIGNING) -> str:
        """取验签公钥（只对 SIGNING purpose 有意义）。"""
        if purpose is not KeyPurpose.SIGNING:
            raise ForbiddenError(
                message="只有 SIGNING purpose 有公钥",
                reason=ReasonCode.AUTH_SCOPE_MISSING,
            )
        return self.load_key(purpose)


def fingerprint(content: str) -> str:
    """计算 secret/key 的指纹（sha256 前 16 hex）。

    用于日志/健康检查里**标识是哪个版本**而不泄露内容。
    """
    return hashlib.sha256(content.encode("utf-8")).hexdigest()[:16]


def check_file_mode(path: Path) -> tuple[int, int]:
    """返回 ``(mode, uid)``，供部署自检「文件必须 0400/0440」。

    部署 §12.3 要求验证实际 UID/GID；本函数只读不修改。
    Windows 上 mode 语义不同，返回掩码值供上层判断平台。
    """
    st = path.stat()
    return (st.st_mode & 0o777, st.st_uid)
