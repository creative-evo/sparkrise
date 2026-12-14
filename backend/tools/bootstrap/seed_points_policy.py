"""积分报价定价策略的受控种子（``validate → plan → apply → verify``）。

## 为什么需要它

``POST /api/v1/account/points-quotes`` 只按**已激活**的
``account_business_policy``（``policy_key='points_quote'``）报价；
库里没有 active 策略时一律 503 ``E0011/POLICY_MISSING``
（见 ``routes/points_quotes.py``）。全新部署的库这张表是空的，
于是生成/局部重生成/爆款交接三条主流程全部「未开通」。

本模块与 ``cli.py`` 同一套四步语义（退出码 0/2/3、零 HTTP 入口、
只调 ``BusinessPolicyRepository`` 不自己拼 SQL），但**独立的策略体与独立入口**：
``cli.py`` 是首操作员 bootstrap（manifest 驱动），这里只种一条定价策略，
两件事的入参、幂等键与验证目标都不同，混进同一子命令会让四步语义失真。

## 四步

| 命令 | 读 DB | 写 DB | 退出码 |
| --- | --- | --- | --- |
| ``validate`` | 否 | 否 | 2 |
| ``plan`` | 是 | 否 | 2 |
| ``apply`` | 是 | 是（publish+activate，同一 UoW） | 2 |
| ``verify`` | 是 | 否 | 3 |

``apply`` 支持 ``--dry-run``：完整走一遍读库与差异判断，但**不写库**。

## 幂等

``uk(scope_key, active_key)`` 保证同一 ``scope_key + policy_key`` 只有一个
active。``apply`` 先比对「当前 active 的策略体」与目标策略体（忽略
``_note``/``_seed_version`` 这类注释字段）：相同则跳过（不产生新版本），
不同才 ``publish`` 新草稿并 ``activate``（``activate`` 内部会把旧版置
retired/NULL）。因此重复跑不会堆积版本。
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from typing import Any

from sqlalchemy import text

EXIT_OK = 0
EXIT_ERROR = 2
EXIT_VERIFY_FAILED = 3

#: 与 ``routes/points_quotes.py:QUOTE_POLICY_KEY`` 必须一致。
POLICY_KEY = "points_quote"
#: 与 ``admin_configurations.py:POLICY_SCHEMA_VERSION`` 一致。
POLICY_SCHEMA_VERSION = "policy-document.v1"
#: 平台行（``tenant_id=None`` → ``scope_key='platform'``）。
PLATFORM_SCOPE_KEY = "platform"

#: 必须配置的 action（取自前端真实调用点，见 ``frontend/src/features/*``）。
#: 缺任一 action，前端选到它就 503；``video.generate`` 的 4 个 mode 必须齐全。
REQUIRED_ACTIONS: tuple[str, ...] = (
    "video.generate",
    "video.shot_regen",
    "viral.production_handoff",
)
REQUIRED_MODES: dict[str, tuple[str, ...]] = {
    # generationRules.ts: GENERATE_MODES
    "video.generate": ("script_to_video", "image_to_video", "avatar_talk", "mixed"),
}

#: 定价阶梯（点数，非负整数）。
#:
#: 依据：按算力/时长档位递增——脚本成片最便宜；图生视频多一轮视觉生成；
#: 数字人讲解含口型驱动与合成；混合档两路合成最贵。局部镜头重生成只跑
#: 单个镜头，约为整片最低档的 1/3；爆款一键交接生产的调度成本最低。
#: ``_note`` 只做记录：``QuoteView`` 只投影 ``cost_points``/``pricing_policy_id``，
#: ``policy_body`` 不会原样回给客户端（``points_quotes.py`` 的 DTO 已核实）。
POLICY_BODY: dict[str, Any] = {
    "schema_version": "points-pricing.v1",
    "currency_unit": "points",
    "quote_ttl_seconds": 300,
    "_seed_version": "2026-12-12.1",
    "_note": (
        "按算力/时长档位递增：脚本成片 < 图生视频 < 数字人讲解 < 混合；"
        "局部镜头重生成按单镜头计；爆款交接生产为调度成本。"
        "该字段仅运维记录，报价接口不返回 policy_body。"
    ),
    "actions": {
        "video.generate": {
            "cost_points": 60,
            "_note": "无 mode 的兜底价 = 最低档脚本成片（前端总会带 mode）。",
            "modes": {
                "script_to_video": {"cost_points": 60, "_note": "单路文本驱动成片"},
                "image_to_video": {"cost_points": 80, "_note": "多一轮视觉生成"},
                "avatar_talk": {"cost_points": 120, "_note": "口型驱动 + 合成"},
                "mixed": {"cost_points": 140, "_note": "两路混合合成，最贵档"},
            },
        },
        "video.shot_regen": {
            "cost_points": 20,
            "_note": "单镜头局部重生成，约为最低成片档的 1/3。",
        },
        "viral.production_handoff": {
            "cost_points": 15,
            "_note": "爆款结果一键交接生产，仅调度成本。",
        },
    },
}

#: 注释性字段，不参与幂等比对（改说明文字不应产生新版本）。
_COMMENT_KEYS = frozenset({"_note", "_seed_version"})


# ---------------------------------------------------------------------------
# validate：纯结构校验，不连库
# ---------------------------------------------------------------------------


def validate_body(body: dict[str, Any]) -> list[str]:
    """返回问题列表；空表示通过。"""
    problems: list[str] = []
    actions = body.get("actions")
    if not isinstance(actions, dict):
        return ["policy_body.actions 缺失或不是对象"]

    for action in REQUIRED_ACTIONS:
        entry = actions.get(action)
        if not isinstance(entry, dict):
            problems.append(f"缺少 action: {action}")
            continue
        if not _is_nonneg_int(entry.get("cost_points")):
            problems.append(f"{action}.cost_points 不是非负整数")
        modes = entry.get("modes")
        for mode in REQUIRED_MODES.get(action, ()):
            if not isinstance(modes, dict) or not isinstance(modes.get(mode), dict):
                problems.append(f"{action} 缺少 mode: {mode}")
            elif not _is_nonneg_int(modes[mode].get("cost_points")):
                problems.append(f"{action}.modes.{mode}.cost_points 不是非负整数")

    ttl = body.get("quote_ttl_seconds")
    if ttl is not None and not _is_nonneg_int(ttl):
        problems.append("quote_ttl_seconds 不是非负整数")
    return problems


def _is_nonneg_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def _normalized(body: dict[str, Any]) -> dict[str, Any]:
    """去掉注释字段后的规范形态，用于幂等比对。"""
    return {k: v for k, v in body.items() if k not in _COMMENT_KEYS}


# ---------------------------------------------------------------------------
# DB 侧：读当前 active
# ---------------------------------------------------------------------------


async def _read_active(engine) -> dict[str, Any] | None:
    from sparkrise.modules.account.infrastructure.persistence.billing_repositories import (
        BusinessPolicyRepository,
    )
    from sparkrise.common.db import session_scope

    async with session_scope(engine) as db:
        row = await BusinessPolicyRepository().get_active(
            db, policy_key=POLICY_KEY, tenant_id=None
        )
        await db.commit()
    return row


async def _read_platform_rows(engine) -> list[dict[str, Any]]:
    async with engine.connect() as conn:
        rows = (
            await conn.execute(
                text(
                    "SELECT policy_id, policy_key, scope_key, version_no,"
                    " status, active_key, activated_at, revision"
                    "  FROM account_business_policy"
                    " WHERE scope_key = :sk AND policy_key = :pk"
                    " ORDER BY version_no DESC"
                ),
                {"sk": PLATFORM_SCOPE_KEY, "pk": POLICY_KEY},
            )
        ).mappings().all()
    return [dict(r) for r in rows]


# ---------------------------------------------------------------------------
# 各步
# ---------------------------------------------------------------------------


async def _plan(engine) -> tuple[dict[str, Any], bool]:
    active = await _read_active(engine)
    rows = await _read_platform_rows(engine)
    same = active is not None and _normalized(
        active.get("policy_body") or {}
    ) == _normalized(POLICY_BODY)
    # 只有一个 active 才是正常状态；出现多条 active 说明唯一键被绕过，
    # 这种情况 plan 直接判为冲突（退出码 2），不能继续 apply。
    active_rows = [r for r in rows if r["status"] == "active"]
    conflict = len(active_rows) > 1
    payload = {
        "stage": "plan",
        "policy_key": POLICY_KEY,
        "platform_rows": [
            {
                "policy_id": r["policy_id"],
                "version_no": r["version_no"],
                "status": r["status"],
                "active_key": r["active_key"],
            }
            for r in rows
        ],
        "current_active": (
            None
            if active is None
            else {
                "policy_id": active["policy_id"],
                "version_no": active["version_no"],
                "scope_key": active.get("scope_key"),
            }
        ),
        "would_apply": "skip" if same else "publish+activate",
        "idempotent": same,
        "conflict": (
            f"存在 {len(active_rows)} 条 active 行（唯一键被绕过）" if conflict else None
        ),
        "next_steps": (
            ["已存在同内容 active 策略，apply 将跳过（不产生新版本）。"]
            if same
            else ["apply 将发布一条新草稿并激活（旧 active 自动退休）。"]
        ),
    }
    return payload, not conflict


async def _apply(engine, *, dry_run: bool) -> tuple[dict[str, Any], bool]:
    from sparkrise.common.db import session_scope
    from sparkrise.modules.account.infrastructure.persistence.billing_repositories import (
        BusinessPolicyRepository,
    )

    active = await _read_active(engine)
    if active is not None and _normalized(
        active.get("policy_body") or {}
    ) == _normalized(POLICY_BODY):
        return (
            {
                "stage": "apply",
                "outcome": "skipped-idempotent",
                "policy_id": active["policy_id"],
                "version_no": active["version_no"],
                "status": "active",
            },
            True,
        )

    if dry_run:
        return (
            {
                "stage": "apply",
                "dry_run": True,
                "would_publish": True,
                "would_activate": True,
                "previous_active": None if active is None else active["policy_id"],
                "policy_body": POLICY_BODY,
            },
            True,
        )

    repo = BusinessPolicyRepository()
    async with session_scope(engine) as db:
        published = await repo.publish(
            db,
            tenant_id=None,
            policy_key=POLICY_KEY,
            policy_body=POLICY_BODY,
            schema_version=POLICY_SCHEMA_VERSION,
        )
        await db.flush()
        # 取刚发布行的 revision（activate 需要 expected_revision）
        rev = (
            await db.execute(
                text(
                    "SELECT revision FROM account_business_policy WHERE policy_id = :p"
                ),
                {"p": published["policy_id"]},
            )
        ).scalar_one()
        await repo.activate(
            db, policy_id=published["policy_id"], expected_revision=int(rev)
        )
        await db.commit()

    return (
        {
            "stage": "apply",
            "outcome": "published+activated",
            "policy_id": published["policy_id"],
            "version_no": published["version_no"],
            "status": "active",
        },
        True,
    )


async def _verify(engine) -> tuple[dict[str, Any], bool]:
    active = await _read_active(engine)
    rows = await _read_platform_rows(engine)
    active_count = sum(
        1 for r in rows if r["status"] == "active" and r["active_key"] == POLICY_KEY
    )
    ok = True
    failures: list[str] = []
    if active is None:
        ok = False
        failures.append("平台无 active 的 points_quote 策略")
    else:
        body = active.get("policy_body") or {}
        problems = validate_body(body)
        if problems:
            ok = False
            failures.extend(problems)
        if _normalized(body) != _normalized(POLICY_BODY):
            ok = False
            failures.append("active 策略体与预期不一致")
    if active_count != 1:
        ok = False
        failures.append(f"platform+points_quote 的 active 行数为 {active_count}（应为 1）")

    actions_present = (
        sorted((active.get("policy_body") or {}).get("actions", {}).keys())
        if active
        else []
    )
    payload = {
        "stage": "verify",
        "ok": ok,
        "failures": failures,
        "policy_id": None if active is None else active["policy_id"],
        "version_no": None if active is None else active["version_no"],
        "status": "active" if active else None,
        "active_count": active_count,
        "actions_present": actions_present,
        "actions_required": list(REQUIRED_ACTIONS),
    }
    return payload, ok


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="seed_points_policy",
        description=(
            "受控种子：平台级 points_quote 定价策略（validate→plan→apply→verify）。"
            "仅本地运行，零 HTTP 入口。"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "四步顺序：validate(不连库) → plan(只读) → apply(写库, 需 --dry-run 可空跑) "
            "→ verify(只读核对)。退出码 0=成功 / 2=错误 / 3=核对不通过。"
        ),
    )
    sub = parser.add_subparsers(dest="command", required=True, metavar="COMMAND")
    for name, help_text in (
        ("validate", "只校验策略体结构（非负整数 / 必需 action 与 mode），不连库"),
        ("plan", "差异预览（只读）：当前 active、历史版本、是否幂等跳过"),
        ("apply", "发布并激活（幂等；--dry-run 只空跑不写库）"),
        ("verify", "核对：active 存在且唯一、策略体与预期一致"),
    ):
        sp = sub.add_parser(name, help=help_text)
        if name == "apply":
            sp.add_argument(
                "--dry-run",
                action="store_true",
                help="只走读库与差异判断，不写库",
            )
    return parser


def _dump(payload: dict[str, Any]) -> None:
    print(json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=False))


async def _run(command: str, *, dry_run: bool) -> int:
    from sparkrise.common.config.settings import get_settings
    from sparkrise.common.db import build_engine, dispose

    settings = get_settings()
    engine = build_engine(settings)
    try:
        if command == "plan":
            payload, ok = await _plan(engine)
            _dump(payload)
            return EXIT_OK if ok else EXIT_ERROR
        if command == "apply":
            payload, _ = await _apply(engine, dry_run=dry_run)
            _dump(payload)
            return EXIT_OK
        payload, ok = await _verify(engine)
        _dump(payload)
        return EXIT_OK if ok else EXIT_VERIFY_FAILED
    finally:
        await dispose(engine)


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)

    if args.command == "validate":
        problems = validate_body(POLICY_BODY)
        payload = {
            "stage": "validate",
            "ok": not problems,
            "problems": problems,
            "policy_key": POLICY_KEY,
            "schema_version": POLICY_SCHEMA_VERSION,
            "actions": list(REQUIRED_ACTIONS),
            "policy_body": POLICY_BODY,
        }
        _dump(payload)
        return EXIT_OK if not problems else EXIT_ERROR

    try:
        return asyncio.run(_run(args.command, dry_run=getattr(args, "dry_run", False)))
    except Exception as exc:  # noqa: BLE001
        # 不打印可能含 DSN/口令的堆栈
        print(
            json.dumps(
                {"stage": args.command, "error": f"{type(exc).__name__}: {exc}"},
                ensure_ascii=False,
                indent=2,
            ),
            file=sys.stderr,
        )
        return EXIT_ERROR


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
