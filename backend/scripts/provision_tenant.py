#!/usr/bin/env python
"""开通一个客户租户（运维用，`25` §20.2 I5 + I6）。

## 这个脚本解决什么问题

`tenant.create` 走管理端双人审批，需要先有人能登录管理端；而**全新部署**
的机器上还没有任何租户，客户登录后 `GET /context` 直接 403——
因为 ``account_role_capability`` 是空的（权限判定读表，表空=没有能力）。
运维需要一条**不需要先有客户登录**的路径把第一个租户开出来，
这就是本脚本（`25` §20.3「专门只有初始安全根的路径用仅部署身份开放的本地
CLI，不暴露网络」）。

## 建什么（与 `tenant.create` 完全同一份实现）

1. ``account_tenant``
2. ``account_workspace``（默认工作空间）
3. ``account_role_capability`` **32 行**（4 角色 × 8 能力）
4. ``account_points_account``（0 点）
5. 首管理员一次性邀请（**原链接只在本次 stdout 出现一次**）
6. ``asset_library`` + 层级容器 + 唯一根节点（asset 自己的事务，I6）

## 幂等

重复执行不会建第二个同名租户/工作空间/库：ID 由名称确定性派生，
能力行靠唯一键，邀请按 ``(租户, 登录名, 角色, pending)`` 去重。
**重复执行不会再打印邀请链接**（原 token 服务端不可再现）。

## 用法

```bash
cd backend
set -a; . ./.env.e2e; set +a          # 或生产环境变量
PYTHONPATH=src ./.venv/Scripts/python.exe scripts/provision_tenant.py \
    --tenant-name "示例品牌" \
    --workspace-name "主工作空间" \
    --admin-login "owner@example.com" \
    --operator-id op_xxx              # 邀请人（审计留痕）
```

输出是 JSON（含 ``admin_claim_url``）。**它只出现这一次**——
脚本不落盘、不写日志。
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path

# 允许直接 `python scripts/provision_tenant.py` 而不必先 pip install -e
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="开通一个客户租户（幂等；可重复执行）",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    parser.add_argument("--tenant-name", required=True, help="租户名称（真实名称，不要占位）")
    parser.add_argument(
        "--workspace-name", required=True, help="默认工作空间名称"
    )
    parser.add_argument(
        "--admin-login",
        default=None,
        help="首管理员登录名；不给则只开通租户、不发邀请（之后经 AC-16 补发）",
    )
    parser.add_argument(
        "--admin-role",
        default="admin",
        help="首管理员角色（只接受 03 四角色：admin/planner/editor/viewer）",
    )
    parser.add_argument(
        "--library-name",
        default=None,
        help="默认素材库名称；默认与工作空间同名。传空串表示不建库",
    )
    parser.add_argument(
        "--operator-id",
        default=None,
        help="发起开通的平台工作人员 ID（写进邀请的 created_by_operator_id，便于审计）",
    )
    parser.add_argument(
        "--service",
        default=None,
        help="受控离线初始化服务编码（与 --operator-id 二选一即可，用于首租户 bootstrap）",
    )
    parser.add_argument(
        "--scope-grant",
        action="append",
        default=[],
        metavar="RESOURCE_TYPE:RESOURCE_ID:ACTION1,ACTION2",
        help="首管理员的资源授权（可重复），例：library:lib_x:read,write",
    )
    parser.add_argument(
        "--json", action="store_true", help="只输出 JSON（默认也是 JSON，保留此开关供脚本化）"
    )
    return parser


def _parse_scope_grants(raw: list[str]) -> dict:
    """``RESOURCE_TYPE:RESOURCE_ID:ACTION1,ACTION2`` → ``{grants:[...]}``。"""
    grants = []
    for item in raw:
        parts = item.split(":")
        if len(parts) != 3:
            raise SystemExit(f"--scope-grant 格式不对：{item!r}")
        resource_type, resource_id, actions = parts
        grants.append(
            {
                "resource_type": resource_type.strip(),
                "resource_id": resource_id.strip(),
                "actions": [a.strip() for a in actions.split(",") if a.strip()],
            }
        )
    return {"grants": grants}


#: 全新部署没有平台操作员时的指引（`25` §20.2 I2 + §20.3）。
#: **只给指引，不自动建操作员**——建身份必须走双人签署的 bootstrap，
#: 一旦这里「顺手补一个」，绕过审批的路径就永久存在了。
BOOTSTRAP_GUIDANCE = """平台操作员 {operator_id} 不存在，开通租户会因外键失败
（account_customer_invitation.created_by_operator_id → account_platform_operator）。

全新部署必须先执行受审离线 bootstrap 创建首个/首两位平台操作员（`25` §20.2 I2）：

  cd backend
  set -a; . ./.env.e2e; set +a          # 或生产环境变量
  PYTHONPATH=src ./.venv/Scripts/python.exe scripts/bootstrap_first_operator.py \\
      validate --manifest <manifest.json>          # ① 只验结构，输出 manifest_hash
  PYTHONPATH=src ./.venv/Scripts/python.exe scripts/bootstrap_first_operator.py \\
      plan     --manifest <manifest.json>          # ② 差异预览（只读，连库）
  # ③ 两位真实人员核对该 hash 并各自签署 → 回填 approvals[].approval_digest
  PYTHONPATH=src ./.venv/Scripts/python.exe scripts/bootstrap_first_operator.py \\
      apply    --manifest <manifest.json> --expect-hash <manifest_hash>
  PYTHONPATH=src ./.venv/Scripts/python.exe scripts/bootstrap_first_operator.py \\
      verify   --manifest <manifest.json>          # ④ 核对落库与 guard 仍暂停

manifest 里的 oidc_issuer / oidc_subject 必须是真实受信 IdP 的核验结果，
缺少真实人员或 IdP/MFA 证据时**不要编造 ID 继续**（`25` §24）。
本脚本不会代替 bootstrap 自动建操作员——那会绕过双人审批。"""


async def _operator_missing(engine, operator_id: str) -> bool:
    """``account_platform_operator`` 里有没有这个操作员（只读）。

    没有它就别往下走：继续执行只会在写 ``account_customer_invitation``
    时抛 ``IntegrityError (1452)``——那个报错对运维毫无指引价值。
    """
    from sqlalchemy import text

    async with engine.connect() as conn:
        row = (
            await conn.execute(
                text(
                    "SELECT operator_id FROM account_platform_operator"
                    " WHERE operator_id = :o"
                ),
                {"o": operator_id},
            )
        ).first()
    return row is None


def _operator_guidance(operator_id: str) -> str:
    return BOOTSTRAP_GUIDANCE.format(operator_id=operator_id)


async def _run(args: argparse.Namespace) -> int:
    from sparkrise.common.config.settings import get_settings
    from sparkrise.common.db import build_engine, dispose
    from sparkrise.modules.account.application.tenant_provisioning import (
        TenantProvisioner,
        TenantProvisionRequest,
    )
    from sparkrise.modules.account.infrastructure.adapters.asset_library_provisioner import (
        AssetLibraryProvisioner,
    )

    settings = get_settings()
    engine = build_engine(settings)
    try:
        # 开跑前的可读检查（`25` §20.2 I2）：操作员不存在时直接给指引，
        # 不让运维在一条 SQL 外键报错里猜发生了什么。**不自动补建**。
        if args.operator_id and await _operator_missing(engine, args.operator_id):
            print(_operator_guidance(args.operator_id), file=sys.stderr)
            return 3
        request = TenantProvisionRequest(
            tenant_name=args.tenant_name,
            workspace_name=args.workspace_name,
            admin_login_name=args.admin_login,
            admin_role_code=args.admin_role,
            library_name=(
                args.workspace_name if args.library_name is None else args.library_name
            )
            or None,
            scope_grants=_parse_scope_grants(args.scope_grant),
            invited_by_operator_id=args.operator_id,
            created_by_service=args.service,
        )
        provisioner = TenantProvisioner(
            library_port=AssetLibraryProvisioner(engine)
        )
        result = await provisioner.provision(engine, request)
    finally:
        await dispose(engine)

    payload = result.to_summary()
    if result.claim_token:
        settings_public = str(getattr(settings, "public_base_url", "") or "").rstrip("/")
        path = f"/invite#token={result.claim_token}"
        payload["admin_claim_url"] = f"{settings_public}{path}" if settings_public else path
        payload["admin_claim_url_notice"] = (
            "此链接只显示这一次，服务端只存 hash，无法再次取回；"
            "请立即经可信渠道交付给首管理员，不要贴进工单/群聊截图"
        )
    else:
        payload["admin_claim_url"] = None

    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return asyncio.run(_run(args))
    except SystemExit:
        raise
    except Exception as exc:  # noqa: BLE001
        # 不打印堆栈里可能出现的 DSN/口令；只报类型与消息
        print(
            json.dumps(
                {"error": type(exc).__name__, "message": str(exc)},
                ensure_ascii=False,
            ),
            file=sys.stderr,
        )
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
