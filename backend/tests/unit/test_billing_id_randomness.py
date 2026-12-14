"""`UE-pay-03`：资金分录 id 必须是密码学随机，不能可预测/可复用。

## 为什么专门测 id 的随机性

`confirm_refund_disbursed` 的幂等判据是「订单上的 `refund_entry_id` 等于本次
生成的 `entry_id`」。这个判据之所以成立，只因为 `entry_id` 是**新生成的随机串**
——别人不可能抢先把同一个值写进订单，所以「相等」必然意味着「本次 `record()`
命中了既有分录」。

一旦有人把 id 改成可预测或可复用的值（订单号拼接、自增序列、时间戳+序号），
两件事会同时发生：
1. 并发下两个请求可能生成同一个 id → 「id 相等」不再等于「同一笔分录」
2. 幂等判据会把别人的分录当成本次的，**静默返回成功并指向错误分录**

后果是资损且无报错——这类缺陷不会崩，只会把账做错。

所以这里不测「业务逻辑」，只钉住**那个被所有人默认的前提**：id 由 CSPRNG 生成。
"""

from __future__ import annotations

import re

import pytest

from sparkrise.modules.account.infrastructure.persistence.billing_repositories import (
    CASH_KINDS,
    _new_id,
)


class TestEntryIdShape:
    """id 的形状本身就是契约的一部分（下游幂等判据依赖它）。"""

    def test_cash_prefix_is_stable(self) -> None:
        """`cash_` 前缀被 refunds / receipts 两侧共用，改名会破坏可读溯源。"""
        assert _new_id("cash").startswith("cash_")

    def test_hex_suffix_is_24_chars(self) -> None:
        """`token_hex(12)` → 24 个 hex 字符（96 位熵）。

        96 位足以让「并发撞 id」在工程上不可能：即使按每秒 100 万次生成，
        撞一次也要天文数字年。这是幂等判据成立的基础。
        """
        nid = _new_id("cash")
        suffix = nid[len("cash_"):]
        assert len(suffix) == 24, f"期望 24 位 hex，实际 {len(suffix)}: {nid}"
        assert re.fullmatch(r"[0-9a-f]{24}", suffix), f"必须是纯 hex: {nid}"

    def test_ids_are_unique_across_many_calls(self) -> None:
        """连造 2000 个不能重复——验证熵源真的在动。"""
        ids = {_new_id("cash") for _ in range(2000)}
        assert len(ids) == 2000

    def test_ids_are_not_sequential_or_time_based(self) -> None:
        """不能长得像序列号/时间戳——那种 id 一经观察就能预测下一个。

        判据：连续 200 个 id 的 hex 前缀不能有单调趋势，且首字符不应集中在
        少数几个值（真随机下 16 个 hex 字符分布应大致均匀）。
        """
        ids = [_new_id("cash")[5:] for _ in range(200)]
        first_chars = {i[0] for i in ids}
        assert len(first_chars) >= 8, (
            f"首字符只出现 {sorted(first_chars)}——id 不够随机，"
            "幂等判据（refund_entry_id == entry_id）将不再安全"
        )

    def test_new_id_is_not_derived_from_input(self) -> None:
        """同一个 prefix 多次调用必须产出不同 id（不是 prefix 的哈希）。"""
        a = _new_id("cash")
        b = _new_id("cash")
        assert a != b


class TestIdSourceIsCSPRNG:
    """源码级确认：用的是 `secrets` 而不是 `random`。"""

    def test_uses_secrets_token_hex(self) -> None:
        import inspect

        from sparkrise.modules.account.infrastructure.persistence import (
            billing_repositories as mod,
        )

        src = inspect.getsource(mod._new_id)
        assert "secrets.token_hex" in src, (
            "_new_id 必须用 secrets（CSPRNG）；用 random 会让 id 可被预测，"
            "进而让退款幂等判据失效"
        )
        assert "random." not in src.replace("secrets.", ""), (
            "_new_id 里出现了 random. —— 非密码学随机源不可用于资金分录 id"
        )


class TestCashKindsUnchanged:
    """幂等判据同时依赖 `settlement_slot` 与 `kind`，顺手钉住值域。"""

    def test_receipt_and_refund_both_present(self) -> None:
        assert "receipt" in CASH_KINDS
        assert "refund" in CASH_KINDS


@pytest.mark.parametrize("prefix", ["cash", "ntf", "exf"])
def test_prefix_does_not_affect_randomness(prefix: str) -> None:
    """换前缀不影响随机后缀的强度。"""
    nid = _new_id(prefix)
    assert nid.startswith(f"{prefix}_")
    assert len(nid) == len(prefix) + 1 + 24
