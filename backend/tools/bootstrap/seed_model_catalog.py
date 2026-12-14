"""模型目录 + 准入策略的**受控示例种子**（``validate → plan → apply → verify → purge``）。

## 为什么需要它

`AS-21 GET /api/v1/asset/model-options` 的响应是**两个集合的交集**：

| 半边 | 表 | 谁写 |
| --- | --- | --- |
| 目录能力（``status='active'``） | ``ai_model_version`` | AI 域（真实目录导入） |
| 选用权限（本库本阶段 ``enabled``） | ``asset_model_access_policy`` | asset 侧 `AS-22` |

**只种一半等于没种**：只有目录行 → 交集为空；只有策略行 → 交集也为空。
全新部署的库两张表都是空的，于是客户在「模型」页永远看到
「当前阶段没有可用模型」——这不是缺陷，但它是「装完就能看」与
「装完还得猜怎么配」的差别。

而且没有受控脚本时，运维的下一招一定是手写 ``INSERT`` 打进生产库：
绕过 ``provider_code`` 白名单、绕开 ``uk`` 去重、把真实模型名写成示例名。
那比给一个只有 5 个显式子命令的脚本危险得多。

## 与 ``seed_points_policy.py`` 的关系

同一套四步语义（退出码 0/2/3、零 HTTP 入口、写库只走仓储），但**独立入口**：
那份种的是平台级定价策略，本份种的是「某租户某库一个阶段的可选模型」，
入参、幂等键与验证目标都不同，混进同一子命令会让四步语义失真。

## 种出来的是**示例**，不是业务数据

- ``provider_code='mock'``：白名单里的真实取值，同时一眼看出「这不是真供应商」
- ``display_name`` 必带「示例」字样（``--display-name`` 也强制校验这一点）
- ``model_version_id`` 必须带 ``mver_example_`` 前缀
- **不改平台目录**：种的是 ``catalog_scope='tenant'`` 的租户私有目录，
  只有本租户能看到；不往 ``scope_key='platform'`` 写，避免示例模型污染全平台
- 示例模型的 ``adapter_key`` 是占位值：**不保证能真实调用**。它只验证
  「目录 ∩ 权限」这条链路能出数据；真要生成，模型必须由 AI 域按真实
  供应商导入（本脚本刻意不假装能跑真实推理）

## 幂等

按两张表各自的唯一键比对，**不靠「试插再查错」**：

| 表 | 唯一键 | 相同则 | 不同则 |
| --- | --- | --- | --- |
| ``ai_model_version`` | ``(scope_key, provider_code, model_code, version_tag)`` | 跳过 | **拒绝（退出码 2）**：模型版本按契约不可原地改（换配置必须发新版本），要改就换 ``--model-version-id`` 或先 ``purge`` |
| ``asset_model_access_policy`` | ``(tenant, scope_key, model_version_id, stage)`` | 跳过 | ``upsert``（策略本就是可改的，改的是开关不是版本） |

比对只看**语义字段**（``display_name`` / ``status`` / ``enabled`` / ``is_default``），
不看 ``created_at`` / ``updated_at`` / ``revision`` —— 那三个每次写都会变，
拿它们比对会让「重复跑」永远判成「有差异」。
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import text

EXIT_OK = 0
EXIT_ERROR = 2
EXIT_VERIFY_FAILED = 3

#: 示例模型的 id 前缀。``purge`` 只删这个前缀（或显示名带「示例」）的行，
#: 双条件是为了「误传一个真实 model_version_id 也删不掉」。
EXAMPLE_ID_PREFIX = "mver_example_"
#: 示例显示名必须包含的字样（``--display-name`` 会被强制校验）。
EXAMPLE_NAME_MARK = "示例"

#: 供应商编码：取白名单里的 ``mock``，一眼可见「不是真供应商」。
PROVIDER_CODE = "mock"
#: 模型版本标签（模型配置不可变，换配置必须发新 ``version_tag``）。
VERSION_TAG = "v1"
#: 币种（DDL 要求 3 位 ISO 4217；示例价不代表真实成本）。
CURRENCY = "CNY"
#: 示例定价：``pricing`` NOT NULL 且仓储拒绝空对象，所以必须给一个。
#: 只在 AI 域计费链路里才有意义——示例模型不参与真实调用，故取最小价。
EXAMPLE_PRICING: dict[str, Any] = {
    "unit_points": 1,
    "_note": "示例定价，仅用于连通性验证，不代表真实成本",
}

#: 占位适配器键：一眼看出「这不是可真跑的适配器」。
#: 真实生成需要 AI 域按供应商注册适配器，本脚本刻意不假装能跑推理。
EXAMPLE_ADAPTER_KEY = "seed_example_not_callable"

#: 显式 INSERT（理由见 ``_apply`` 里的长注释：仓储不接受调用方指定 id，
#: 而本脚本两行靠 id 关联）。
_INSERT_MODEL_SQL = """
INSERT INTO ai_model_version (
    model_version_id, catalog_scope, owner_tenant_id, scope_key,
    legacy_model_id, provider_code, model_code, version_tag,
    capabilities, input_schema_version, pricing, currency,
    region_policy, status, created_at, updated_at, revision,
    provider_account_ref, adapter_type, adapter_key,
    adapter_config, display_name
) VALUES (
    :mvid, :cs, :own, :skey,
    NULL, :pcode, :mcode, :vtag,
    CAST(:caps AS JSON), :isv, CAST(:pricing AS JSON), :cur,
    CAST(:rpolicy AS JSON), :st, :now, :now, 1,
    NULL, :atype, :akey,
    CAST(:aconf AS JSON), :dname
)
"""


def _now_naive() -> Any:
    """DDL 是 ``DATETIME(6)``（无时区）；统一写 UTC-naive，与其他写入方一致。"""
    from sparkrise.common.db import to_db_naive

    return to_db_naive(datetime.now(UTC))


def _validate_example_values() -> list[str]:
    """补上 ``ModelVersionRepository.create`` 会做的那三条校验。

    绕过仓储就得自己守这三条，否则「示例」行会带着非法供应商编码 /
    空定价进库——那正是仓储存在的意义，不该因为换了写入路径就丢掉。
    """
    from sparkrise.modules.ai.infrastructure.persistence.repositories import (
        PROVIDER_CODES,
    )

    problems: list[str] = []
    if PROVIDER_CODE not in PROVIDER_CODES:
        problems.append(f"供应商编码 {PROVIDER_CODE} 不在白名单 {sorted(PROVIDER_CODES)}")
    if len(CURRENCY) != 3 or not CURRENCY.isalpha():
        problems.append(f"币种 {CURRENCY} 不是 3 位 ISO 4217")
    if not EXAMPLE_PRICING:
        problems.append("pricing 不能为空（没有价格无法计费）")
    return problems


# ---------------------------------------------------------------------------
# 参数 → 规范化的种子描述（不连库）
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class SeedSpec:
    """一次种子操作的完整目标状态。"""

    tenant_id: str
    stage: str
    model_version_id: str
    display_name: str
    enabled: bool
    is_default: bool
    library_id: str | None

    @property
    def catalog_scope_key(self) -> str:
        """租户私有目录的 ``scope_key``（`26` §48：``tenant:<id>``）。"""
        return f"tenant:{self.tenant_id}"


def validate_spec(spec: SeedSpec) -> list[str]:
    """结构与「像不像示例」的校验；返回问题列表，空表示通过。

    这些规则不是形式主义：``display_name`` 不带「示例」时，一张真正的
    客户截图里就会出现一个假模型名，谁也不知道它从哪来。
    """
    problems: list[str] = []
    if not spec.tenant_id.strip():
        problems.append("--tenant 不能为空")
    if not spec.stage.strip() or len(spec.stage) > 32:
        problems.append("--stage 必填且不超过 32 字符（DDL VARCHAR(32)）")
    if not spec.model_version_id.startswith(EXAMPLE_ID_PREFIX):
        problems.append(
            f"--model-version-id 必须以 {EXAMPLE_ID_PREFIX} 开头"
            f"（否则 purge 认不出它，也容易与真实目录撞名）"
        )
    if len(spec.model_version_id) > 150:
        problems.append("--model-version-id 超过 150 字符（DDL VARCHAR(150)）")
    if EXAMPLE_NAME_MARK not in spec.display_name:
        problems.append(
            f"--display-name 必须包含「{EXAMPLE_NAME_MARK}」字样："
            f"种出来的是示例配置，不能被当成真实模型目录"
        )
    if not spec.display_name.strip() or len(spec.display_name) > 255:
        problems.append("--display-name 必填且不超过 255 字符（DDL VARCHAR(255)）")
    return problems


# ---------------------------------------------------------------------------
# DB 侧读取（只读）
# ---------------------------------------------------------------------------


async def _resolve_library(
    engine, spec: SeedSpec
) -> tuple[dict[str, Any] | None, str | None]:
    """定位策略落地的 ``library_id`` 与 ``workspace_id``。

    ``asset_model_access_policy`` 的两个 NOT NULL 列（``workspace_id``）与
    作用域键（``scope_key = library:<id>``）都必须有值，而``--library`` 是可选的。
    这里**不猜**：

    - 传了 ``--library``：必须存在于该租户且 ``status='enabled'``
    - 没传：该租户 ``enabled`` 库**恰好一个**才继续；0 个或多个都报错，
      让你显式指定——猜错库等于把权限配到别的项目上
    """
    async with engine.connect() as conn:
        rows = (
            await conn.execute(
                text(
                    "SELECT library_id, workspace_id, library_name"
                    "  FROM asset_library"
                    " WHERE tenant_id = :t AND status = 'enabled'"
                    " ORDER BY library_id"
                ),
                {"t": spec.tenant_id},
            )
        ).mappings().all()
    found = [dict(r) for r in rows]

    if spec.library_id:
        for row in found:
            if row["library_id"] == spec.library_id:
                return row, None
        return None, (
            f"素材库 {spec.library_id} 不属于租户 {spec.tenant_id} 或未启用"
            f"（该租户可用库：{[r['library_id'] for r in found]}）"
        )

    if len(found) == 1:
        return found[0], None
    return None, (
        f"租户 {spec.tenant_id} 有 {len(found)} 个可用素材库，"
        f"请用 --library 显式指定（不猜：猜错库等于把权限配到别的项目上）"
        f"：{[r['library_id'] for r in found]}"
    )


async def _read_model(engine, spec: SeedSpec) -> dict[str, Any] | None:
    async with engine.connect() as conn:
        row = (
            await conn.execute(
                text(
                    "SELECT model_version_id, display_name, status, scope_key"
                    "  FROM ai_model_version"
                    " WHERE scope_key = :sk AND provider_code = :p"
                    "   AND model_code = :mc AND version_tag = :vt"
                    " LIMIT 1"
                ),
                {
                    "sk": spec.catalog_scope_key,
                    "p": PROVIDER_CODE,
                    "mc": spec.model_version_id,
                    "vt": VERSION_TAG,
                },
            )
        ).mappings().first()
    return dict(row) if row else None


async def _read_policy(
    engine, spec: SeedSpec, library_id: str
) -> dict[str, Any] | None:
    async with engine.connect() as conn:
        row = (
            await conn.execute(
                text(
                    "SELECT policy_id, enabled, is_default, revision"
                    "  FROM asset_model_access_policy"
                    " WHERE tenant_id = :t AND scope_key = :sk"
                    "   AND model_version_id = :mv AND stage = :st"
                    " LIMIT 1"
                ),
                {
                    "t": spec.tenant_id,
                    "sk": f"library:{library_id}",
                    "mv": spec.model_version_id,
                    "st": spec.stage,
                },
            )
        ).mappings().first()
    return dict(row) if row else None


# ---------------------------------------------------------------------------
# 各步
# ---------------------------------------------------------------------------


def _model_diff(existing: dict[str, Any] | None, spec: SeedSpec) -> str | None:
    """目录行的语义差异；``None`` 表示无需改动。"""
    if existing is None:
        return "missing"
    # 唯一键相同但**主键不同**：说明库里那行不是本脚本种的（或不带 id 由别的
    # 写入方生成的）。这时策略行指着的 id 与目录行的 id 对不上，交集恒空——
    # 必须当成硬冲突报出来，不能被「uk 命中」骗成幂等跳过。
    if str(existing["model_version_id"]) != spec.model_version_id:
        return (
            f"同一 (scope,供应商,模型码,版本) 已存在但 id 是 "
            f"{existing['model_version_id']}，不是 {spec.model_version_id}"
        )
    if str(existing["display_name"]) != spec.display_name:
        return f"display_name 不同（库里 {existing['display_name']!r}）"
    if str(existing["status"]) != "active":
        return f"status 不是 active（库里 {existing['status']!r}）"
    return None


def _policy_diff(
    existing: dict[str, Any] | None, spec: SeedSpec
) -> str | None:
    if existing is None:
        return "missing"
    if bool(existing["enabled"]) != spec.enabled:
        return f"enabled 不同（库里 {bool(existing['enabled'])}）"
    if bool(existing["is_default"]) != spec.is_default:
        return f"is_default 不同（库里 {bool(existing['is_default'])}）"
    return None


async def _plan(engine, spec: SeedSpec) -> tuple[dict[str, Any], bool]:
    library, problem = await _resolve_library(engine, spec)
    if library is None:
        return (
            {"stage": "plan", "ok": False, "error": problem, "spec": _spec_json(spec)},
            False,
        )

    model = await _read_model(engine, spec)
    policy = await _read_policy(engine, spec, library["library_id"])
    model_diff = _model_diff(model, spec)
    policy_diff = _policy_diff(policy, spec)

    # 模型已存在但语义不同 → 不可原地改（契约：换配置必须发新版本），
    # 这是硬冲突，plan 直接判失败，别让 apply 去「顺手覆盖」
    hard_conflict = model_diff is not None and model_diff != "missing"

    payload = {
        "stage": "plan",
        "ok": not hard_conflict,
        "spec": _spec_json(spec),
        "library": {
            "library_id": library["library_id"],
            "workspace_id": library["workspace_id"],
            "library_name": library.get("library_name"),
            "policy_scope_key": f"library:{library['library_id']}",
        },
        "catalog_row": None if model is None else {
            "model_version_id": model["model_version_id"],
            "display_name": model["display_name"],
            "status": model["status"],
            "scope_key": model["scope_key"],
        },
        "policy_row": None if policy is None else {
            "policy_id": policy["policy_id"],
            "enabled": bool(policy["enabled"]),
            "is_default": bool(policy["is_default"]),
            "revision": int(policy["revision"]),
        },
        "model_diff": model_diff,
        "policy_diff": policy_diff,
        "would_apply": (
            "skip" if model_diff is None and policy_diff is None else "write"
        ),
        "idempotent": model_diff is None and policy_diff is None,
        "conflict": (
            f"目录行已存在但内容不同：{model_diff}。模型版本按契约不可原地修改，"
            f"请换 --model-version-id 或先 purge"
            if hard_conflict
            else None
        ),
        "next_steps": _next_steps(model_diff, policy_diff, hard_conflict),
    }
    return payload, not hard_conflict


def _next_steps(
    model_diff: str | None, policy_diff: str | None, hard_conflict: bool
) -> list[str]:
    if hard_conflict:
        return ["不要原地改目录行：换 --model-version-id 重新种，或 purge 后重种。"]
    if model_diff is None and policy_diff is None:
        return ["目录行与策略行都已符合预期，apply 将跳过（不写库）。"]
    steps: list[str] = []
    if model_diff == "missing":
        steps.append("apply 将插入 1 条租户私有目录行（ai_model_version，status=active）。")
    if policy_diff == "missing":
        steps.append("apply 将插入 1 条准入策略行（asset_model_access_policy，enabled 按参数）。")
    elif policy_diff is not None:
        steps.append(f"apply 将 upsert 策略行（{policy_diff}）。")
    return steps


async def _apply(engine, spec: SeedSpec, *, dry_run: bool) -> tuple[dict[str, Any], bool]:
    library, problem = await _resolve_library(engine, spec)
    if library is None:
        return ({"stage": "apply", "ok": False, "error": problem}, False)

    model = await _read_model(engine, spec)
    policy = await _read_policy(engine, spec, library["library_id"])
    model_diff = _model_diff(model, spec)
    policy_diff = _policy_diff(policy, spec)

    if model_diff is not None and model_diff != "missing":
        return (
            {
                "stage": "apply",
                "ok": False,
                "error": (
                    f"目录行已存在但内容不同：{model_diff}。"
                    f"模型版本不可原地修改（换配置必须发新版本）："
                    f"请换 --model-version-id 或先 purge"
                ),
            },
            False,
        )

    if model_diff is None and policy_diff is None:
        return (
            {
                "stage": "apply",
                "outcome": "skipped-idempotent",
                "model_version_id": spec.model_version_id,
                "policy_id": policy["policy_id"] if policy else None,
            },
            True,
        )

    if dry_run:
        return (
            {
                "stage": "apply",
                "dry_run": True,
                "would_insert_model": model_diff == "missing",
                "would_write_policy": policy_diff is not None,
                "policy_scope_key": f"library:{library['library_id']}",
                "display_name": spec.display_name,
                "enabled": spec.enabled,
                "is_default": spec.is_default,
                "note": "dry-run：未写库",
            },
            True,
        )

    from sparkrise.common.db import session_scope
    from sparkrise.modules.asset.infrastructure.persistence.artifact_repository import (
        ModelAccessPolicyRepository,
    )

    written_model = False
    if model_diff == "missing":
        # ## 为什么这里不走 ``ModelVersionRepository.create``
        #
        # 本脚本种的两行**靠 ``model_version_id`` 关联**（策略行指向目录行），
        # 所以这个 id 必须由调用方给定、且重复运行要能算出来。
        # 而 ``ModelVersionRepository.create`` 内部是 ``mvid = _new_id("mver")``
        # ——**不接受调用方指定 id**（DDL 要求「由应用生成稳定不透明ID」，它把这个
        # 「应用」理解成了仓储自己）。用它种出来的行 id 是随机的，第二次跑既认不出
        # 上一次种的那行，也没法让策略行指向它：本脚本第一次实现就是这么翻的
        # （目录行 id = ``mver_f59a...``，策略行写的是 ``mver_example_production_v1``，
        # 交集恒空，``verify`` 直接红）。
        #
        # 所以这里显式 INSERT。**不因此丢掉仓储的校验**：
        # ``_validate_example_values`` 把 ``create`` 会做的三件事补上了
        # （供应商白名单 / 币种 3 位 / pricing 非空），值也全部来自本模块常量。
        async with session_scope(engine) as db:
            await db.execute(
                text(_INSERT_MODEL_SQL),
                {
                    "mvid": spec.model_version_id,
                    "cs": "tenant",
                    "own": spec.tenant_id,
                    "skey": spec.catalog_scope_key,
                    "pcode": PROVIDER_CODE,
                    "mcode": spec.model_version_id,
                    "vtag": VERSION_TAG,
                    "caps": json.dumps(
                        {"modality": ["text"], "_example": True},
                        ensure_ascii=False,
                    ),
                    "isv": "v1",
                    "pricing": json.dumps(EXAMPLE_PRICING, ensure_ascii=False),
                    "cur": CURRENCY,
                    "rpolicy": json.dumps({}, ensure_ascii=False),
                    "st": "active",
                    "now": _now_naive(),
                    "atype": "openai_compatible",
                    "akey": EXAMPLE_ADAPTER_KEY,
                    "aconf": json.dumps({}, ensure_ascii=False),
                    "dname": spec.display_name,
                },
            )
            await db.commit()
        written_model = True

    written_policy = None
    if policy_diff is not None:
        # 策略行归 asset 域：upsert 按 (tenant, scope_key, model, stage) 幂等
        async with session_scope(engine) as db:
            written_policy = await ModelAccessPolicyRepository().upsert(
                db,
                tenant_id=spec.tenant_id,
                workspace_id=str(library["workspace_id"]),
                model_version_id=spec.model_version_id,
                stage=spec.stage,
                scope_key=f"library:{library['library_id']}",
                enabled=spec.enabled,
                is_default=spec.is_default,
                default_stage=spec.stage if spec.is_default else None,
                library_id=str(library["library_id"]),
            )
            await db.commit()

    return (
        {
            "stage": "apply",
            "outcome": "written",
            "inserted_model": written_model,
            "model_version_id": spec.model_version_id,
            "policy_id": None if written_policy is None else written_policy["policy_id"],
            "policy_created": bool(written_policy and written_policy.get("created")),
            "policy_scope_key": f"library:{library['library_id']}",
            "display_name": spec.display_name,
            "enabled": spec.enabled,
        },
        True,
    )


async def _verify(engine, spec: SeedSpec) -> tuple[dict[str, Any], bool]:
    """种完**直接跑一遍 AS-21 的交集**（不经 HTTP），确认 `items` 里真能看到它。"""
    library, problem = await _resolve_library(engine, spec)
    if library is None:
        return ({"stage": "verify", "ok": False, "error": problem}, False)

    from sparkrise.common.db import session_scope
    from sparkrise.modules.ai.infrastructure.adapters.model_catalog import (
        AiModelCatalogAdapter,
    )
    from sparkrise.modules.asset.application.queries.model_options import (
        select_model_options,
    )
    from sparkrise.modules.asset.infrastructure.persistence.artifact_repository import (
        ModelAccessPolicyRepository,
    )

    catalog = await AiModelCatalogAdapter(engine).list_public_models(
        tenant_id=spec.tenant_id
    )
    async with session_scope(engine) as db:
        rows, _ = await ModelAccessPolicyRepository().list_by_scope(
            db,
            tenant_id=spec.tenant_id,
            scope_key=f"library:{library['library_id']}",
            limit=200,
        )
    options = select_model_options(
        catalog=catalog,
        policies=[r for r in rows if str(r.get("stage")) == spec.stage],
        stage=spec.stage,
    )
    ids = [o.model_version_id for o in options]

    # enabled=False 是「有意排除」：此时不该出现在 items 里
    present = spec.model_version_id in ids
    ok = present if spec.enabled else not present
    failures: list[str] = []
    if spec.enabled and not present:
        failures.append(
            f"items 里没有 {spec.model_version_id}：目录行或策略行缺一半，交集为空"
        )
    if not spec.enabled and present:
        failures.append(
            f"策略已停用，但 {spec.model_version_id} 仍出现在 items 里（停用没生效）"
        )

    return (
        {
            "stage": "verify",
            "ok": ok,
            "failures": failures,
            "tenant_id": spec.tenant_id,
            "library_id": library["library_id"],
            "stage_name": spec.stage,
            "model_version_id": spec.model_version_id,
            "enabled": spec.enabled,
            # 这一行就是 AS-21 会返回的 items 规模
            "as21_items_count": len(ids),
            "as21_items": [
                {"model_version_id": o.model_version_id, "display_name": o.display_name}
                for o in options
            ],
        },
        ok,
    )


async def _purge(engine, spec: SeedSpec, *, dry_run: bool) -> tuple[dict[str, Any], bool]:
    """删掉本脚本种的两行（**只认示例特征**，防误删真实数据）。"""
    library, problem = await _resolve_library(engine, spec)
    if library is None:
        return ({"stage": "purge", "ok": False, "error": problem}, False)

    model = await _read_model(engine, spec)
    policy = await _read_policy(engine, spec, library["library_id"])

    looks_example = spec.model_version_id.startswith(EXAMPLE_ID_PREFIX) and (
        model is None or EXAMPLE_NAME_MARK in str(model["display_name"])
    )
    if not looks_example:
        return (
            {
                "stage": "purge",
                "ok": False,
                "error": (
                    f"拒绝删除：{spec.model_version_id} 不是示例行"
                    f"（要求 id 前缀 {EXAMPLE_ID_PREFIX} 且 display_name 含「示例」）"
                ),
            },
            False,
        )

    if dry_run:
        return (
            {
                "stage": "purge",
                "dry_run": True,
                "would_delete_policy": None if policy is None else policy["policy_id"],
                "would_delete_model": None if model is None else model["model_version_id"],
            },
            True,
        )

    deleted_policy = 0
    deleted_model = 0
    from sparkrise.common.db import session_scope as _session_scope

    async with _session_scope(engine) as db:
        if policy is not None:
            deleted_policy = (
                await db.execute(
                    text(
                        "DELETE FROM asset_model_access_policy WHERE policy_id = :p"
                    ),
                    {"p": policy["policy_id"]},
                )
            ).rowcount or 0
        if model is not None:
            deleted_model = (
                await db.execute(
                    text(
                        "DELETE FROM ai_model_version WHERE model_version_id = :m"
                    ),
                    {"m": model["model_version_id"]},
                )
            ).rowcount or 0
        await db.commit()

    remaining_policy = await _read_policy(engine, spec, library["library_id"])
    remaining_model = await _read_model(engine, spec)
    ok = remaining_policy is None and remaining_model is None
    return (
        {
            "stage": "purge",
            "ok": ok,
            "deleted_policy_rows": deleted_policy,
            "deleted_model_rows": deleted_model,
            "remaining_policy": remaining_policy is not None,
            "remaining_model": remaining_model is not None,
        },
        ok,
    )


def _spec_json(spec: SeedSpec) -> dict[str, Any]:
    return {
        "tenant_id": spec.tenant_id,
        "stage": spec.stage,
        "model_version_id": spec.model_version_id,
        "display_name": spec.display_name,
        "enabled": spec.enabled,
        "is_default": spec.is_default,
        "library_id": spec.library_id,
        "catalog_scope_key": spec.catalog_scope_key,
        "provider_code": PROVIDER_CODE,
        "version_tag": VERSION_TAG,
    }


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def _add_seed_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--tenant", required=True, help="租户 id（必需，不猜）")
    parser.add_argument(
        "--stage",
        required=True,
        help="阶段名（≤32 字符，如 production；与 AS-22 的 stage 同口径，必需）",
    )
    parser.add_argument(
        "--model-version-id",
        default=None,
        help=f"模型版本 id（必须以 {EXAMPLE_ID_PREFIX} 开头；缺省 = {EXAMPLE_ID_PREFIX}<stage>_v1）",
    )
    parser.add_argument(
        "--display-name",
        default=None,
        help=f"用户可见名（必须含「{EXAMPLE_NAME_MARK}」；缺省 = 示例模型（<stage>）",
    )
    parser.add_argument(
        "--enabled",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="策略开关（--no-enabled 用来演示「目录有、权限无」）",
    )
    parser.add_argument(
        "--is-default",
        action=argparse.BooleanOptionalAction,
        default=False,
        help="是否设为该范围该阶段的默认模型",
    )
    parser.add_argument(
        "--library",
        default=None,
        help="素材库 id（策略作用域 = library:<id>）；该租户只有一个可用库时可省略",
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="seed_model_catalog",
        description=(
            "受控示例种子：某租户某库一个阶段的「模型目录 ∩ 准入策略」"
            "（validate→plan→apply→verify→purge）。仅本地运行，零 HTTP 入口。"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "顺序：validate(不连库) → plan(只读) → apply(写库, --dry-run 可空跑) "
            "→ verify(只读，直接跑一遍 AS-21 交集) → purge(收尾, del 示例行)。\n"
            "退出码 0=成功 / 2=错误或冲突 / 3=核对不通过。\n"
            "\n"
            "【重要】示例模型仅用于打通「目录 → 策略 → 交集」链路：\n"
            "  adapter_key=seed_example_not_callable，不可用于真实生成；\n"
            "  真实使用前必须替换为真实供应商目录（本脚本不写入任何可调用适配器）。\n"
            "  种完 AS-21 返回 200 只证明「页面上能看到模型」，不证明「能生成」。\n"
        ),
    )
    sub = parser.add_subparsers(dest="command", required=True, metavar="COMMAND")
    helps = {
        "validate": "只校验参数与示例特征（不连库）",
        "plan": "差异预览（只读）：现有目录行/策略行、是否幂等跳过",
        "apply": "写库（幂等；--dry-run 只空跑）",
        "verify": "核对：直接跑 AS-21 的交集，确认 items 里有（或没有）它",
        "purge": "删除本脚本种的示例行（只认 mver_example_ + 「示例」）",
    }
    for name, help_text in helps.items():
        sp = sub.add_parser(name, help=help_text)
        _add_seed_args(sp)
        if name in {"apply", "purge"}:
            sp.add_argument("--dry-run", action="store_true", help="只空跑，不写库")
    return parser


def _spec_from_args(args: argparse.Namespace) -> SeedSpec:
    stage = args.stage.strip()
    return SeedSpec(
        tenant_id=args.tenant.strip(),
        stage=stage,
        model_version_id=(
            args.model_version_id or f"{EXAMPLE_ID_PREFIX}{stage}_v1"
        ).strip(),
        display_name=(
            args.display_name
            or f"示例模型（{stage}）—— 连通性验证用，请替换为真实目录"
        ).strip(),
        enabled=bool(args.enabled),
        is_default=bool(args.is_default),
        library_id=(args.library or None),
    )


def _dump(payload: dict[str, Any]) -> None:
    print(json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=False))


async def _run(command: str, spec: SeedSpec, *, dry_run: bool) -> int:
    from sparkrise.common.config.settings import get_settings
    from sparkrise.common.db import build_engine, dispose

    engine = build_engine(get_settings())
    try:
        if command == "plan":
            payload, ok = await _plan(engine, spec)
            _dump(payload)
            return EXIT_OK if ok else EXIT_ERROR
        if command == "apply":
            payload, ok = await _apply(engine, spec, dry_run=dry_run)
            _dump(payload)
            return EXIT_OK if ok else EXIT_ERROR
        if command == "purge":
            payload, ok = await _purge(engine, spec, dry_run=dry_run)
            _dump(payload)
            return EXIT_OK if ok else EXIT_ERROR
        payload, ok = await _verify(engine, spec)
        _dump(payload)
        return EXIT_OK if ok else EXIT_VERIFY_FAILED
    finally:
        await dispose(engine)


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    spec = _spec_from_args(args)

    if args.command == "validate":
        problems = validate_spec(spec) + _validate_example_values()
        _dump(
            {
                "stage": "validate",
                "ok": not problems,
                "problems": problems,
                "spec": _spec_json(spec),
                "writes_target": {
                    "ai_model_version": "1 行（catalog_scope=tenant，仅本租户可见）",
                    "asset_model_access_policy": "1 行（scope_key=library:<id>）",
                },
                "not_callable": (
                    "示例模型的 adapter_key 是占位值：只验证「目录 ∩ 权限」链路，"
                    "不保证能真实调用；真实模型须由 AI 域按供应商导入"
                ),
            }
        )
        return EXIT_OK if not problems else EXIT_ERROR

    problems = validate_spec(spec) + _validate_example_values()
    if problems:
        print(
            json.dumps(
                {"stage": args.command, "ok": False, "problems": problems},
                ensure_ascii=False,
                indent=2,
            ),
            file=sys.stderr,
        )
        return EXIT_ERROR

    try:
        return asyncio.run(
            _run(args.command, spec, dry_run=getattr(args, "dry_run", False))
        )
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
