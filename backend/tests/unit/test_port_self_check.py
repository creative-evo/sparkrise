"""启动自检：外部能力端口为空时必须**说出来**（`UE-port-20`）。

## 为什么要有这条

`common/external_ports.py` 的设计是「没注册就显式失败」——这比假成功好。
但失败发生在**运行时**：用户点「生成」等几十秒才看到 `PortNotConfiguredError`，
运维部署完是不知道的。

而全仓生产侧 **0 处 `register_port()`**：12 个能力全部未注册，启动过程
一言不发。于是「部署成功」和「能力可用」被混为一谈。

`app/lifespan.py` 现在会在启动日志里报出「缺哪些能力」。本文件守两件事：

1. `CAPABILITIES` 与实际的 `CAP_*` 常量**不脱节**（新增能力忘了登记 → 自检漏报，
   而漏报的恰恰是新增的那个）；
2. 自检的判定逻辑方向正确（未注册 → 进 missing；全注册 → missing 为空）。
"""

from __future__ import annotations

import re
from pathlib import Path

from sparkrise.common import external_ports


def test_capabilities_covers_every_cap_constant() -> None:
    """`CAPABILITIES` 必须覆盖模块里每一个 `CAP_*` 常量。

    ## 这条守的是什么

    如果新增 `CAP_XXX` 却忘了加进 `CAPABILITIES`，启动自检就会**漏报它**——
    而漏报的正是新加的那个能力，等于自检越用越不准。这是「集中列表」这种
    设计最典型的退化方式。

    做法：从**源码文本**里抽出所有 `CAP_* = "..."` 赋值，与 `CAPABILITIES` 比对。
    这里用源码文本是合理的——要断言的就是「常量定义」这一静态事实本身。
    """
    src = Path(external_ports.__file__).read_text(encoding="utf-8")
    defined = set(re.findall(r'^(CAP_[A-Z_]+)\s*=\s*"', src, re.MULTILINE))

    # 排除自检辅助符号（若将来有 CAP_ 开头的非能力常量）
    assert defined, "没扫到任何 CAP_* 常量，扫描逻辑失效"

    listed = set()
    for name in defined:
        value = getattr(external_ports, name)
        if value in external_ports.CAPABILITIES:
            listed.add(name)

    missing = defined - listed
    assert not missing, (
        f"这些 CAP_* 常量没进 CAPABILITIES，启动自检会漏报它们：{sorted(missing)}"
    )


def test_capabilities_has_no_duplicates() -> None:
    """能力名是跨进程契约，重复会让「注册了 A 却查到 B」。"""
    caps = external_ports.CAPABILITIES
    assert len(caps) == len(set(caps)), f"CAPABILITIES 有重复：{caps}"


def test_unregistered_shows_up_as_missing() -> None:
    """未注册的能力必须出现在 missing 里（自检的判定方向）。"""
    external_ports.reset_ports()
    registered = external_ports.registered_capabilities()
    missing = [c for c in external_ports.CAPABILITIES if c not in registered]

    assert registered == [], "测试起点应为空注册表"
    # 全部 12 个都该被报出来，一个都不能少
    assert len(missing) == len(external_ports.CAPABILITIES)
    assert "asset.transcribe" in missing
    assert "plan.generate" in missing


def test_fully_registered_yields_empty_missing() -> None:
    """全部注册后 missing 为空（避免自检永远报「缺」而失去信号价值）。"""
    external_ports.reset_ports()
    for cap in external_ports.CAPABILITIES:
        external_ports.register_port(cap, lambda **_kw: None)

    try:
        registered = external_ports.registered_capabilities()
        missing = [c for c in external_ports.CAPABILITIES if c not in registered]
        assert missing == []
    finally:
        external_ports.reset_ports()
