"""密钥流加密（仅标准库）。用于在会话数据里保存需要回读的短小敏感值。

## 为什么不用 AES

环境里没有 ``cryptography`` 包，也不该为「加密一个 32 字节的 token」
引入 50MB 依赖。标准库没有对称加密原语，所以用 HMAC 派生密钥流。

## 构造

``HMAC-SHA256`` 计数模式密钥流 + XOR：

- 密钥流每一块 = ``HMAC(master_key, nonce || counter_be32)``
- 每次加密用新的随机 nonce（``secrets.token_bytes(16)``）
- 密文 = ``nonce(16B) || XOR(明文, 密钥流)``，整体 base64url（无填充）

## 安全边界（务必如实理解）

- **没有 MAC**：本函数**不提供密码学意义上的完整性保护**。定向前缀
  ``_CANARY`` 只能检测「位被改了」（翻转/截断/换密钥），不足以抵抗
  知道算法的人构造出合法密文。所以**只用于「泄露了也不致命」的值**。
  CSRF token 正属此类：能伪造它的前提是已经拿到会话 Cookie，而那时
  攻击者本来就能做任何事。
- **不用于**：口令、会话 token、密钥材料——那些只存 hash 或根本不存。
- 换部署（master_key 变化）后旧密文解不开，退化为「取不到」，可接受。
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import secrets

#: nonce 长度（随机前缀，保证同一明文两次密封密文不同）
_NONCE_LEN = 16

#: 明文前的固定标记：解密后校验它，用于发现损坏/被改动（不是 MAC，见模块文档）
_CANARY = b"srcs1"


def _keystream(master_key: bytes, nonce: bytes, length: int) -> bytes:
    """按块派生密钥流：每块 ``HMAC(master, nonce || counter)``。"""
    out = bytearray()
    counter = 0
    while len(out) < length:
        block = hmac.new(
            master_key, nonce + counter.to_bytes(4, "big"), hashlib.sha256
        ).digest()
        out.extend(block)
        counter += 1
    return bytes(out[:length])


def _xor(data: bytes, stream: bytes) -> bytes:
    return bytes(a ^ b for a, b in zip(data, stream, strict=True))


def seal(master_key: bytes, plaintext: str) -> str:
    """加密，返回 ``base64url(nonce || ciphertext)``（无 ``=`` 填充）。"""
    nonce = secrets.token_bytes(_NONCE_LEN)
    body = _CANARY + plaintext.encode("utf-8")
    sealed = nonce + _xor(body, _keystream(master_key, nonce, len(body)))
    return base64.urlsafe_b64encode(sealed).rstrip(b"=").decode("ascii")


def unseal(master_key: bytes, sealed: str) -> str | None:
    """解密。**任何异常都返回 ``None``**，不抛。

    会话数据损坏应表现为「CSRF 需重新获取」，而不是 500。
    """
    try:
        if not sealed:
            return None
        # 补回被去掉的 base64 填充
        raw = base64.urlsafe_b64decode(sealed + "=" * (-len(sealed) % 4))
        if len(raw) <= _NONCE_LEN + len(_CANARY):
            return None
        nonce, ciphertext = raw[:_NONCE_LEN], raw[_NONCE_LEN:]
        body = _xor(ciphertext, _keystream(master_key, nonce, len(ciphertext)))
        if not body.startswith(_CANARY):
            # 密钥不匹配或密文被改：当作「取不到」，不猜测修复
            return None
        return body[len(_CANARY) :].decode("utf-8")
    except Exception:  # noqa: BLE001 —— 输入来自 Redis，任何形态都可能
        return None
