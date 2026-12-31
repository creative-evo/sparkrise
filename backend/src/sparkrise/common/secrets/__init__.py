"""密钥取值的公共 helper（跨适配器复用）。

``SecretStr`` / 普通 ``str`` 统一取明文并去首尾空白；
**只做取值**，不打印、不落日志。
"""

from __future__ import annotations

from typing import Any

__all__ = ["secret_value"]


def secret_value(value: Any) -> str:
    """``SecretStr`` / ``str`` 统一取值（只在这里取，别处不得出现明文）。"""
    if value is None:
        return ""
    getter = getattr(value, "get_secret_value", None)
    return str(getter() if getter is not None else value).strip()
