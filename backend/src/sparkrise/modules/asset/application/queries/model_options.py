"""`AS-21` 的交集算法（**纯函数**，不碰 DB、不碰 HTTP）。

## 交集是什么

`03:71`：

> `GET /model-options` | stage/当前范围 | **AI 目录能力与 asset 选用权限交集**，
> 只返回可公开字段

两个集合分别来自两个模块，谁也不能读对方的表：

| 集合 | 来源 | 谁提供 |
| --- | --- | --- |
| 目录能力（可用模型） | ``ai_model_version``（``status='active'``） | `AiModelCatalogPort` |
| 选用权限（本库本阶段启用） | ``asset_model_access_policy``（``enabled``） | `ModelAccessPolicyRepository` |

本文件只做**集合运算**，两侧都进函数参数。这样它可以在没有 MySQL、
没有 FastAPI 的地方被单测直接打——交集规则正是这条接口的核心，
不该只能靠「起个库点一下」来验证。

## 两条必须钉死的规则

1. **两侧都必须在**：策略里留着但目录已下线/未上架的版本**不能**出现在结果里。
   否则用户选了它，要到真正发起生成时才在 AI 侧失败（`AS-21` 的
   「只返回可公开字段」也就形同虚设——目录里已经不公开了）。
2. **``enabled=False`` 的策略等于没配**：停用就是把权限收回，
   结果里不能再有它。这一条最容易被写成「有策略就给」，于是停用永远不生效。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable, Mapping, Sequence

#: 目录里「可用」的状态。``draft``/``retired``/``disabled`` 都不是可用。
AVAILABLE_MODEL_STATUS = "active"


@dataclass(frozen=True)
class ModelOption:
    """交集结果里的一项（`AS-21` 的可公开字段）。"""

    model_version_id: str
    display_name: str
    stage: str
    enabled: bool


def select_model_options(
    *,
    catalog: Iterable[object],
    policies: Sequence[Mapping[str, object]],
    stage: str,
) -> list[ModelOption]:
    """求交集，返回**已按目录顺序**排列的可选模型。

    ``catalog`` 里每项需要有 ``model_version_id`` / ``display_name`` /
    ``status`` 三个属性（即 `PublicModelView`）；``policies`` 是
    `ModelAccessPolicyRepository.list_by_scope` 的行（``model_version_id`` /
    ``stage`` / ``enabled`` / ``is_default``）。

    ## 为什么输出顺序跟目录走

    目录已按 ``display_name`` 排好序。若改成「按策略落库顺序」，
    同一个库在不同时间打开会看到不一样的下拉顺序——用户会以为模型变了。
    """
    by_id: dict[str, object] = {}
    for model in catalog:
        status = str(getattr(model, "status", ""))
        if status != AVAILABLE_MODEL_STATUS:
            # 目录里有但不可用（草稿/退役/停用）——不是「可选」
            continue
        by_id[str(getattr(model, "model_version_id"))] = model

    allowed: set[str] = set()
    for row in policies:
        if bool(row.get("enabled")):
            allowed.add(str(row.get("model_version_id")))

    out: list[ModelOption] = []
    for model in catalog:
        mvid = str(getattr(model, "model_version_id", ""))
        if mvid not in by_id or mvid not in allowed:
            continue
        # ``stage`` 用**请求阶段**而不是策略行上的 stage：策略已按该阶段过滤，
        # 两者必然相等；若不等说明仓储的 stage 过滤失效，那是另一个 bug，
        # 这里不靠「回填策略行的 stage」把它掩盖过去。
        out.append(
            ModelOption(
                model_version_id=mvid,
                display_name=str(getattr(model, "display_name")),
                stage=stage,
                enabled=True,
            )
        )
    return out


def pick_default_model(
    options: Sequence[ModelOption], policies: Sequence[Mapping[str, object]]
) -> str | None:
    """在**交集结果内部**挑默认模型；没有就返回 ``None``。

    ## 为什么必须在交集内部挑

    策略里 ``is_default=True`` 的那个模型完全可能已经不在目录里（下线了）。
    若直接把它当默认返回，前端会预选一个用户根本选不到的模型——
    提交时才报「模型不可用」。所以默认值也要过一遍交集。

    ## 多个 ``is_default`` 时的确定性

    ``uk (tenant, scope_key, default_stage)`` 保证一个作用域只有一个
    **默认阶段**，并不保证只有一个 ``is_default`` 的模型行。真出现多行时
    取 ``model_version_id`` 字典序最小的那个：**确定性**比「看起来智能」重要，
    否则同一份数据两次请求给出不同默认值。
    """
    available = {o.model_version_id for o in options}
    flagged = sorted(
        {
            str(row.get("model_version_id"))
            for row in policies
            if bool(row.get("is_default")) and bool(row.get("enabled"))
        }
        & available
    )
    return flagged[0] if flagged else None


def policy_revision(policies: Iterable[Mapping[str, object]]) -> int:
    """本作用域策略集合的修订号（`ModelOptions.revision`）。

    ## 这个数字是什么

    是该作用域下**所有**策略行的最大 ``revision``（没有策略时为 0）。
    它是「这一屏可选模型对应哪一版策略配置」的**并发标记**：
    两个管理员同时改策略时，客户端可以据此发现自己看的已经过期。

    **不是**业务版本号、也不是行数——所以不要拿它做「第 N 版策略」的展示。
    """
    return max((int(row.get("revision") or 0) for row in policies), default=0)
