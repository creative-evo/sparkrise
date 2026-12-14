"""``crypto_stream`` 单元测试：往返、随机 nonce、损坏输入不抛。"""

from __future__ import annotations

import base64

import pytest

from sparkrise.common.crypto_stream import _NONCE_LEN, seal, unseal

KEY = b"k" * 32


class TestRoundTrip:
    def test_round_trip(self) -> None:
        assert unseal(KEY, seal(KEY, "hello-csrf")) == "hello-csrf"

    def test_round_trip_unicode(self) -> None:
        token = "会话-token-1234"
        assert unseal(KEY, seal(KEY, token)) == token

    def test_same_plaintext_differs(self) -> None:
        """nonce 随机：同一明文两次密文必须不同（否则可做相等性观察）。"""
        a = seal(KEY, "same")
        b = seal(KEY, "same")
        assert a != b
        assert unseal(KEY, a) == unseal(KEY, b) == "same"

    def test_no_plaintext_in_output(self) -> None:
        """密文里不得出现明文子串——这是「不落明文」的底线。"""
        token = "abcdef0123456789" * 4
        assert token not in seal(KEY, token)


class TestCorruption:
    def test_tampered_ciphertext_returns_none(self) -> None:
        """篡改密文 → ``None``（不抛）。"""
        sealed = seal(KEY, "value")
        raw = bytearray(base64.urlsafe_b64decode(sealed + "=" * (-len(sealed) % 4)))
        raw[-1] ^= 0xFF
        tampered = base64.urlsafe_b64encode(bytes(raw)).rstrip(b"=").decode()
        assert unseal(KEY, tampered) is None

    def test_tampered_nonce_returns_none(self) -> None:
        sealed = seal(KEY, "value")
        raw = bytearray(base64.urlsafe_b64decode(sealed + "=" * (-len(sealed) % 4)))
        raw[0] ^= 0x01
        tampered = base64.urlsafe_b64encode(bytes(raw)).rstrip(b"=").decode()
        assert unseal(KEY, tampered) is None

    def test_empty_returns_none(self) -> None:
        assert unseal(KEY, "") is None

    def test_invalid_base64_returns_none(self) -> None:
        assert unseal(KEY, "!!!not-base64!!!") is None

    def test_too_short_returns_none(self) -> None:
        short = base64.urlsafe_b64encode(b"x" * _NONCE_LEN).rstrip(b"=").decode()
        assert unseal(KEY, short) is None

    def test_wrong_key_never_raises(self) -> None:
        """错误密钥：返回 ``None`` 或乱码，**但绝不许抛**。"""
        sealed = seal(KEY, "value")
        out = unseal(b"w" * 32, sealed)
        assert out is None or isinstance(out, str)

    def test_random_garbage_never_raises(self) -> None:
        for payload in ("a", "====", "ÿ" * 40, "A" * 23):
            assert unseal(KEY, payload) is None


class TestDocumentedLimits:
    def test_no_mac_is_documented(self) -> None:
        """安全性边界必须写在模块文档里（不是 MAC，不用于高敏值）。"""
        from sparkrise.common import crypto_stream

        doc = crypto_stream.__doc__ or ""
        assert "没有 MAC" in doc
        assert "CSRF" in doc


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(pytest.main([__file__, "-q"]))
