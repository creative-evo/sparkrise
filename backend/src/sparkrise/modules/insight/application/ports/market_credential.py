"""市场供应商凭据端口（只读 Secret 挂载设计，不读 ENV / 不读 Settings 明文）。

## 为什么默认实现恒失败

供应商 API Key（蝉妈妈 ``cmm_api_key``）按 `31` §29 / 部署 §12 必须来自
**仓外只读 Secret 挂载**（bootstrap v2 白名单，仅 worker-integration 登记），
不能从环境变量/代码明文读。默认实现 ``UnconfiguredMarketCredential``
恒抛 ``CredentialUnavailableError``——这是 fail-closed：没挂载就没有凭据，
不存在"回退到空串/示例 Key 先跑起来"的路径。

真实挂载点（bootstrap v2）落地前，生产装配不会注册可外呼的供应商适配器；
离线契约测试通过构造注入假凭据（不落盘、不进日志）。
"""

from __future__ import annotations

from typing import Any, Protocol, runtime_checkable


class CredentialUnavailableError(Exception):
    """凭据未挂载/未配置——显式失败，不返回空串冒充可用。"""

    def __init__(self, provider: str) -> None:
        super().__init__(f"市场供应商凭据未挂载：{provider}")
        self.provider = provider


@runtime_checkable
class MarketCredentialPort(Protocol):
    def read(self, provider: str) -> str:
        """取某供应商的只读凭据值；缺失即抛 :class:`CredentialUnavailableError`。"""
        ...


class UnconfiguredMarketCredential:
    """默认实现：任何读取都 fail-closed。

    测试/部署装配可注入其他实现（如受控文件读取）；**不得**在实现里
    读 ``os.environ`` 或把值写进日志/repr。
    """

    def read(self, provider: str) -> str:
        raise CredentialUnavailableError(provider)


class SettingsMarketCredential:
    """从 ``Settings.cmm_api_key`` 读凭据（CHG-013 / 31 §29.12 落地实现）。

    生产值来自 bootstrap v2 只读挂载（仅 worker-integration 登记）、经
    ``production_settings`` 注入 ``Settings.cmm_api_key``（SecretStr）；dev 可
    来自 ENV。空即抛 :class:`CredentialUnavailableError`（fail-closed，不回退
    空串/示例 Key）。不直接读 ``os.environ``、不写日志/repr、不返回路径。
    """

    def __init__(self, settings: Any) -> None:
        self._settings = settings

    def read(self, provider: str) -> str:
        value = getattr(self._settings, "cmm_api_key", None)
        getter = getattr(value, "get_secret_value", None)
        secret = str(getter() if getter is not None else (value or "")).strip()
        if not secret:
            raise CredentialUnavailableError(provider)
        return secret


__all__ = [
    "CredentialUnavailableError",
    "MarketCredentialPort",
    "SettingsMarketCredential",
    "UnconfiguredMarketCredential",
]
