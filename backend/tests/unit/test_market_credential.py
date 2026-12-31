"""市场凭据端口（CHG-013）：``SettingsMarketCredential`` 真实实现。

- 从 ``Settings.cmm_api_key`` 读值（SecretStr），空/缺省即 fail-closed；
- ``UnconfiguredMarketCredential`` 恒抛（默认实现保持 fail-closed）。
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from pydantic import SecretStr

from sparkrise.modules.insight.application.ports.market_credential import (
    CredentialUnavailableError,
    SettingsMarketCredential,
    UnconfiguredMarketCredential,
)


def test_settings_credential_returns_secret():
    cred = SettingsMarketCredential(SimpleNamespace(cmm_api_key=SecretStr("ak_test")))
    assert cred.read("chanmama") == "ak_test"


def test_settings_credential_empty_raises():
    cred = SettingsMarketCredential(SimpleNamespace(cmm_api_key=SecretStr("")))
    with pytest.raises(CredentialUnavailableError):
        cred.read("chanmama")


def test_settings_credential_missing_field_raises():
    cred = SettingsMarketCredential(SimpleNamespace())
    with pytest.raises(CredentialUnavailableError):
        cred.read("chanmama")


def test_unconfigured_always_raises():
    with pytest.raises(CredentialUnavailableError):
        UnconfiguredMarketCredential().read("chanmama")
