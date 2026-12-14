"""本地 bootstrap CLI：``validate → plan → apply → verify``（`25` §20.3）。

## 为什么是 CLI 而不是路由

`25` §20.3 原文：「专门只有初始安全根的路径用**仅部署身份开放的本地 CLI，
不暴露网络**」；§24 再强调「**不提供公网 bootstrap 或默认口令**」。
所以本模块**没有**任何 HTTP 入口，只能由拿到服务器 shell 与 DB 凭据的运维执行。
文件里的 SQL 也只是两条：一条读 ``alembic_version``（alembic 自己的记账表，
不属于任何业务模块），其余全部走 account 域的用例与仓储。

## 四步各自能做什么、不能做什么

| 命令 | 读 DB | 写 DB | 失败时的退出码 |
| --- | --- | --- | --- |
| ``validate`` | 否 | 否 | 2 |
| ``plan`` | 是 | **否** | 2 |
| ``apply`` | 是 | 是（同一 UoW） | 2 |
| ``verify`` | 是 | 否 | 3（核对不通过） |

``validate`` 不连库：全新机器上库还没起时也要能先验 manifest 结构。

## 用法

```bash
cd backend
set -a; . ./.env           # 或生产环境变量文件
PYTHONPATH=src ./.venv/Scripts/python.exe \
    scripts/bootstrap_first_operator.py validate --manifest /secure/bootstrap.json
# → 输出 manifest_hash；把它交给两位真实人员核对签署

PYTHONPATH=src ./.venv/Scripts/python.exe \
    scripts/bootstrap_first_operator.py plan --manifest /secure/bootstrap.json
# → 差异预览：将建哪些 operator / 库里现有几个 / 幂等状态 / guard 现状

# 两人在 manifest 的 approvals[] 里回填各自的 approval_digest（= plan 输出的 hash）
PYTHONPATH=src ./.venv/Scripts/python.exe \
    scripts/bootstrap_first_operator.py apply --manifest /secure/bootstrap.json \
    --expect-hash <plan 输出的 manifest_hash>

PYTHONPATH=src ./.venv/Scripts/python.exe \
    scripts/bootstrap_first_operator.py verify --manifest /secure/bootstrap.json
```

``apply`` 之后**立刻撤去**：一次性 IdP 客户端材料、``/secure/bootstrap.json``
与本次 shell 环境变量。库里只留 operator 行、审计（含 manifest hash）与幂等回执
（`25` §24「撤去一次性 bootstrap 写身份/受控材料，保批准摘要与回执」）。
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncEngine

from .manifest import (
    BootstrapManifestV1,
    ManifestInvalid,
    load_manifest,
    manifest_hash,
)

EXIT_OK = 0
EXIT_ERROR = 2
EXIT_VERIFY_FAILED = 3


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="bootstrap_first_operator",
        description=(
            "受审离线 bootstrap：建立首个/首两位平台操作员（`25` §20.2 I2）。"
            "仅本地运行，不暴露网络。"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "四步顺序（不能跳步）：\n"
            "  1) validate  只验 manifest 结构与 hash（不连库）\n"
            "  2) plan      差异预览（只读）：将建/已存在/冲突、幂等状态、guard 现状\n"
            "  3) apply     写入两 operator + 审计 + 幂等回执（同一 UoW）\n"
            "  4) verify    核对落库证据与 guard 仍暂停（只读）\n"
        ),
    )
    sub = parser.add_subparsers(dest="command", required=True, metavar="COMMAND")

    for name, help_text in (
        ("validate", "只校验 manifest（结构/上限/禁入项/规范化 hash），不连库"),
        ("plan", "差异预览（只读）：将创建的 operator、现有数量、幂等与 guard 状态"),
        ("apply", "执行写入：需 --expect-hash 固定 manifest hash 与两份独立批准"),
        ("verify", "核对：两 operator 已落库、身份绑定精确、guard 仍暂停"),
    ):
        sp = sub.add_parser(name, help=help_text, description=help_text)
        sp.add_argument(
            "--manifest",
            required=True,
            help="BootstrapManifestV1 文件路径（JSON，≤256KiB，不含任何 Secret）",
        )
        if name == "apply":
            sp.add_argument(
                "--expect-hash",
                required=True,
                help=(
                    "固定本次 manifest 的规范化 SHA256（取自 validate/plan 输出，"
                    "须与两人签署的 hash 一致）"
                ),
            )
    return parser


# --------------------------------------------------------------- 输出小工具


def _dump(payload: dict[str, Any]) -> None:
    print(json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=False))


def _fail(payload: dict[str, Any], *, code: int = EXIT_ERROR) -> int:
    print(json.dumps(payload, ensure_ascii=False, indent=2), file=sys.stderr)
    return code


def _error_payload(kind: str, message: str, **extra: Any) -> dict[str, Any]:
    body: dict[str, Any] = {"stage": kind, "error": message}
    body.update(extra)
    return body


# ------------------------------------------------------------- DB 侧只读探针


async def _read_alembic_head(engine: AsyncEngine) -> dict[str, Any]:
    """读 ``alembic_version.version_num``（alembic 自己的记账表）。

    **不是**任何业务模块的表，所以放在工具里不违反「模块表前缀私有」；
    用 ``text()`` + 只读 SELECT，不做任何建表/迁移动作。
    """
    from sqlalchemy import text

    try:
        async with engine.connect() as conn:
            rows = (await conn.execute(text("SELECT version_num FROM alembic_version"))).all()
    except Exception as exc:  # noqa: BLE001
        return {
            "available": False,
            "heads": [],
            "note": (
                "读不到 alembic_version（库未迁移或表尚未建）："
                f"{type(exc).__name__}。manifest 声明的 schema_heads 无法与实际核验，"
                "需运维确认 DDL 已按同一版本落地"
            ),
        }
    heads = [str(r[0]) for r in rows if r and r[0] is not None]
    if not heads:
        return {
            "available": True,
            "heads": [],
            "note": (
                "alembic_version 为空：本库由 DDL 直接建立而非 alembic 迁移，"
                "manifest 的 schema_heads 仅作记录，无法逐版本比对"
            ),
        }
    return {"available": True, "heads": heads, "note": None}


async def _schema_head_diff(
    engine: AsyncEngine, manifest: BootstrapManifestV1
) -> dict[str, Any]:
    actual = await _read_alembic_head(engine)
    declared = manifest.schema_heads
    mismatch: list[str] = []
    if actual["heads"]:
        for owner, head in declared.items():
            if head not in actual["heads"]:
                mismatch.append(f"{owner}: 声明 {head}，实际 {actual['heads']}")
    return {"declared": declared, "actual": actual, "mismatch": mismatch}


# ------------------------------------------------------------ manifest→需求


def _to_request(manifest: BootstrapManifestV1):
    """manifest → account 域的 owner port DTO（工具目录只做映射）。"""
    from sparkrise.modules.account.application.commands.bootstrap_operators import (
        ApprovalEvidence,
        BootstrapOperatorRequest,
        OperatorBinding,
    )

    return BootstrapOperatorRequest(
        environment=manifest.environment,
        seed_version=manifest.seed_version,
        release_id=manifest.release_id,
        manifest_hash=manifest_hash(manifest),
        bindings=tuple(
            OperatorBinding(
                operator_id=b.operator_id,
                oidc_issuer=b.oidc_issuer,
                oidc_subject=b.oidc_subject,
                display_name=b.display_name,
                role_codes=tuple(b.role_codes),
            )
            for b in manifest.operator_bindings
        ),
        approvals=tuple(
            ApprovalEvidence(
                approval_id=a.approval_id,
                approver_issuer=a.approver_issuer,
                approver_subject=a.approver_subject,
                digest=a.approval_digest,
                identity_verified_by=a.identity_verified_by,
                verified_via=a.verified_via,
            )
            for a in manifest.approvals
        ),
        expires_at=manifest.expires_at,
    )


def _manifest_summary(manifest: BootstrapManifestV1) -> dict[str, Any]:
    return {
        "schema_version": manifest.schema_version,
        "environment": manifest.environment,
        "seed_version": manifest.seed_version,
        "release_id": manifest.release_id,
        "expires_at": manifest.expires_at.astimezone(UTC).isoformat(),
        "expired": manifest.expires_at <= datetime.now(UTC),
        "registry_hashes": manifest.registry_hashes,
        "schema_heads": manifest.schema_heads,
        "guard_profiles": [
            {
                "profile_key": g.profile_key,
                "scope_key": g.scope_key,
                "pause_new_work": g.pause_new_work,
                "pause_new_external_effects": g.pause_new_external_effects,
                "blocked_action_count": len(g.blocked_actions),
            }
            for g in manifest.guard_profiles
        ],
        "operator_bindings": [
            {
                "operator_id": b.operator_id,
                "oidc_issuer": b.oidc_issuer,
                "oidc_subject": b.oidc_subject,
                "display_name": b.display_name,
                "role_codes": b.role_codes,
            }
            for b in manifest.operator_bindings
        ],
        "customer_bootstrap": (
            None
            if manifest.customer_bootstrap is None
            else manifest.customer_bootstrap.model_dump()
        ),
        "seed_object_count": len(manifest.seed_objects),
        "approvals": [
            {
                "approval_id": a.approval_id,
                "approver_issuer": a.approver_issuer,
                "approver_subject": a.approver_subject,
                "verified_via": a.verified_via,
                "acr": a.acr,
                "amr": a.amr,
                "identity_verified_by": a.identity_verified_by,
                "approved_at": a.approved_at.astimezone(UTC).isoformat(),
            }
            for a in manifest.approvals
        ],
    }


# ---------------------------------------------------------------- 主流程


async def _run(command: str, manifest: BootstrapManifestV1, *,
               expect_hash: str | None) -> int:
    from sparkrise.common.config.settings import get_settings
    from sparkrise.common.db import build_engine, dispose, session_scope
    from sparkrise.modules.account.application.commands.bootstrap_operators import (
        FirstOperatorBootstrapper,
    )

    settings = get_settings()
    engine = build_engine(settings)
    try:
        bootstrapper = FirstOperatorBootstrapper(lambda: session_scope(engine))
        request = _to_request(manifest)

        if command == "plan":
            planned = await bootstrapper.plan(request)
            head = await _schema_head_diff(engine, manifest)
            payload = {
                "stage": "plan",
                "manifest_hash": manifest_hash(manifest),
                "manifest": _manifest_summary(manifest),
                "database": planned,
                "migration_head": head,
                "next_steps": [
                    "把 manifest_hash 与 guard/目录 hash 交给两位真实独立人员核对；",
                    "两人在 approvals[] 各自回填 approval_digest = 该 hash（签名不落原 JWT）；",
                    "核对通过后运行 apply --expect-hash <该 hash>。",
                ],
            }
            if planned["conflicts"] or planned["idempotency"] == "mismatch":
                payload["blocked"] = True
                payload["blocked_reason"] = (
                    planned["conflicts"]
                    or ["同一 bootstrap 阶段已用另一个 manifest hash 执行过"]
                )
                _dump(payload)
                return EXIT_ERROR
            _dump(payload)
            return EXIT_OK

        if command == "apply":
            applied = await bootstrapper.apply(request, expected_hash=expect_hash or "")
            payload = {
                "stage": "apply",
                "manifest_hash": manifest_hash(manifest),
                "outcome": applied,
                "next_steps": [
                    "立即撤去一次性材料：manifest 文件、IdP 客户端配置、本次 shell 环境变量；",
                    "运行 verify 核对落库证据；",
                    "两人分别用真实 IdP+MFA 登录 console 强认证，并验证交叉批准成功/自批被拒。",
                ],
            }
            _dump(payload)
            return EXIT_OK

        verified = await bootstrapper.verify(request)
        payload = {
            "stage": "verify",
            "manifest_hash": manifest_hash(manifest),
            "outcome": verified,
            "next_steps": (
                ["核对通过。继续按 25 §20.2 I1/I3 发布 guard 与基础政策（需双人审批）。"]
                if verified["ok"]
                else ["核对未通过：按 failed 列表逐条排查，不要跳过。"]
            ),
        }
        _dump(payload)
        return EXIT_OK if verified["ok"] else EXIT_VERIFY_FAILED
    finally:
        await dispose(engine)


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        manifest = load_manifest(args.manifest)
    except ManifestInvalid as exc:
        return _fail(
            _error_payload(
                args.command,
                exc.message,
                error_code=exc.code,
                hint=(
                    "manifest 只做结构/禁入项校验，不生成任何值。"
                    "缺真实 issuer/subject/批准摘要时请向运维索取，不要填占位。"
                ),
            )
        )

    digest = manifest_hash(manifest)

    if args.command == "validate":
        payload = {
            "stage": "validate",
            "ok": True,
            "manifest_hash": digest,
            "manifest": _manifest_summary(manifest),
            "next_steps": [
                "把 manifest_hash 交给两位真实独立人员核对并各自签署；",
                "随后运行 plan（会连库做差异预览，只读）。",
            ],
        }
        if manifest.expires_at <= datetime.now(UTC):
            payload["ok"] = False
            payload["error"] = (
                "manifest 已过期（expires_at 早于当前时间）。限时 manifest 过期即失效，"
                "重新构造并重新签署。"
            )
            _dump(payload)
            return EXIT_ERROR
        _dump(payload)
        return EXIT_OK

    from sparkrise.common.contracts.errors import AppError

    try:
        return asyncio.run(
            _run(
                args.command,
                manifest,
                expect_hash=getattr(args, "expect_hash", None),
            )
        )
    except AppError as exc:
        # 业务拒绝：原样给出契约原因，不吞成堆栈
        reason = getattr(exc.data, "reason", None) if hasattr(exc, "data") else None
        return _fail(
            _error_payload(
                args.command,
                exc.message,
                error_code=getattr(getattr(exc, "code", None), "value", None)
                or getattr(exc, "code", None),
                reason_code=getattr(reason, "value", None) or reason,
                http_status=getattr(exc, "http_status", None),
                manifest_hash=digest,
            )
        )
    except ManifestInvalid as exc:
        return _fail(
            _error_payload(args.command, exc.message, error_code=exc.code)
        )
    except Exception as exc:  # noqa: BLE001
        # 不打印堆栈里可能出现的 DSN/口令（37 §13.1）
        return _fail(
            _error_payload(
                args.command,
                f"{type(exc).__name__}: {exc}",
                manifest_hash=digest,
                hint="若为数据库错误，先确认连接与迁移状态；不要用重跑来掩盖原因。",
            )
        )


if __name__ == "__main__":  # pragma: no cover - 供 python -m tools.bootstrap.cli
    raise SystemExit(main())
