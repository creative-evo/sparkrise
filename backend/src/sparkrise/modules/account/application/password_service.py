"""口令哈希与校验（Argon2id，PHC 格式）。

依据：
- `26` DBT-001：``password_hash`` 是「经批准的成熟口令KDF编码串，
  包含算法、盐和参数（例如PHC格式）；**不是单次SHA256**」
- `27` §5：客户继续用 **Argon2id**
- `31` §410：登录失败限流（本文件只做恒定时间比较，限流在 limiter）

## 参数选择

Argon2id 的推荐参数（OWASP 2024 / RFC 9106 低内存配置的加倍）：

| 参数 | 值 | 含义 |
| --- | --- | --- |
| ``time_cost`` | 3 | 迭代 3 轮 |
| ``memory_cost`` | 65536 KiB（64 MiB） | 每个哈希占 64MB 内存 |
| ``parallelism`` | 4 | 4 路并行 |

**为什么 memory_cost 要 64MB**：Argon2 的抗 GPU 能力主要来自内存。
若只给 8MB，GPU 可以轻松并行几万个哈希；64MB 让单卡同时只能跑几十个。

**代价**：每次校验约 50-100ms。这是刻意的——登录不是高频操作，
而攻击者的离线爆破成本被抬高 4 个数量级。

## 为什么用 ``PasswordHasher`` 而不是裸 ``argon2.low_level``

``PasswordHasher`` 自动处理：
- 随机盐生成
- 参数嵌入哈希串（升级参数后旧哈希仍可校验）
- ``verify`` 的恒定时间比较

并且 ``check_needs_rehash`` 支持**渐进式升级**：参数变了也不用强制改密。
"""

from __future__ import annotations

import secrets

from sparkrise.common.contracts.errors import ReasonCode, ValidationError
from sparkrise.common.observability.logging import get_logger, log_extra

log = get_logger("account.password")

#: 口令长度限制。上限防 DoS（Argon2 处理超长输入的耗时与长度相关）。
MIN_PASSWORD_LENGTH = 12
MAX_PASSWORD_LENGTH = 128


def _hasher() -> object:
    """惰性构造 PasswordHasher（导入 argon2 有成本，避免模块级导入拖慢启动）。"""
    from argon2 import PasswordHasher

    return PasswordHasher(
        time_cost=3,
        memory_cost=65536,  # 64 MiB
        parallelism=4,
        hash_len=32,
        salt_len=16,
    )


def hash_password(password: str) -> str:
    """计算口令哈希（PHC 字符串）。

    返回形如 ``$argon2id$v=19$m=65536,t=3,p=4$<salt>$<hash>``。
    """
    _validate_password_strength(password)
    ph = _hasher()
    h = ph.hash(password)  # type: ignore[attr-defined]
    return h


def verify_password(stored_hash: str, password: str) -> bool:
    """校验口令。**返回 bool 而非抛异常**，由调用方决定错误码。

    失败原因（口令错/哈希格式坏/算法不支持）**对外不可区分**——
    `31` §410：登录/邀请/恢复统一失败提示，防账号枚举。
    这里的日志也只记 ``error_type``，不记口令或哈希。
    """
    from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError

    if not stored_hash or not password:
        return False
    ph = _hasher()
    try:
        ph.verify(stored_hash, password)  # type: ignore[attr-defined]
        return True
    except VerifyMismatchError:
        return False
    except (VerificationError, InvalidHashError) as exc:
        log.warning(
            "口令哈希格式异常",
            extra=log_extra(
                event_name="password.verify.invalid_hash",
                error_type=type(exc).__name__,
            ),
        )
        return False


def needs_rehash(stored_hash: str) -> bool:
    """判断该哈希是否应升级（参数变化时）。

    登录成功后若返回 True，调用方应用新参数重算并更新
    ``password_hash`` + 递增 ``credential_version``。
    """
    from argon2.exceptions import InvalidHashError

    ph = _hasher()
    try:
        return bool(ph.check_needs_rehash(stored_hash))  # type: ignore[attr-defined]
    except InvalidHashError:
        return True  # 无法解析 → 应重算


def _validate_password_strength(password: str) -> None:
    """基础强度校验（长度）。

    **刻意不做过多的复杂度规则**：
    - 「必须含大小写数字符号」的规则已被 NIST SP 800-63B 反对
      （促使用户用 ``Password1!`` 这类可预测模式）
    - 真正的防线是长度 + 限流 + 泄露库检查（后者需外部服务，后续接入）

    这里只做长度与重复字符检查。
    """
    if len(password) < MIN_PASSWORD_LENGTH:
        raise ValidationError(
            message=f"口令至少 {MIN_PASSWORD_LENGTH} 个字符",
            reason=ReasonCode.VALIDATION_FAILED,
        )
    if len(password) > MAX_PASSWORD_LENGTH:
        raise ValidationError(
            message=f"口令最多 {MAX_PASSWORD_LENGTH} 个字符",
            reason=ReasonCode.VALIDATION_FAILED,
        )
    # 全部同一字符（如 aaaaaaaaaaaa）直接拒
    if len(set(password)) < 4:
        raise ValidationError(
            message="口令过于简单",
            reason=ReasonCode.VALIDATION_FAILED,
        )


def dummy_verify() -> None:
    """消耗与真实校验相当的时间，用于**账号不存在时防时序枚举**。

    `31` §410：登录失败不能通过响应时间区分「账号不存在」与「口令错」。
    账号不存在时调用本函数，让两条路径耗时接近。
    """
    _hasher().hash("dummy-password-for-timing-equalization")  # type: ignore[attr-defined]


def generate_temporary_password() -> str:
    """生成临时口令（邀请领取/重置时用）。

    用 ``secrets`` 而非 ``random``。长度 24，含足够熵。
    """
    return secrets.token_urlsafe(18)  # 18 字节 → 24 字符
