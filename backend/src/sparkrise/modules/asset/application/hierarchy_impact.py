"""`AS-34` 影响集计算（**纯函数，不碰数据库**）。

契约原文要求 dry-run 回答四件事：**影响集 / 权限 / 活跃引用 / 配置兼容**。
本模块只做「把仓储查回来的事实算成结论」，查询在
``infrastructure/persistence/hierarchy_structure.py``，这样才能单测算得对不对
（真库只证明查询查得对不对，两边分开验证）。

## 各 operation 影响什么

| operation | 影响集 | 活跃引用 | 配置兼容 |
| --- | --- | --- | --- |
| ``move_node`` | 被移动节点**整个子树**（闭包边全删重建） | 不阻断（``node_id`` 不变，素材归属仍成立），只报告 | 新父类型→目标类型的边必须在 ``allowed_edges``；``required_ancestor_roles`` 要满足 |
| ``retire_node`` | 该节点及其全部后代（停用阻断新使用） | **阻断**：素材/知识/数字人还挂在上面就必须先解绑 | 根节点不可退役 |
| ``restore_node`` | 同上（反向） | 不阻断 | 父节点仍在、边仍然合法 |
| ``activate_schema`` | 不改节点（影响面是「全库节点按新定义重新解释」） | 不阻断 | **全树预检**：节点的 ``node_type_code`` 都在新 types 里、现有每条父子边都在新 ``allowed_edges`` 里 |

## 为什么「有引用」只对退役阻断

移动一个节点不换 ``node_id``，引用它的素材照样指得到它——把引用当阻断理由
会让「整理一下树」变成不可操作的死结。退役不同：节点停用后它的素材没有归属，
必须先决定这些素材去哪。契约 `03` 只要求「返回活跃引用」，阻断规则由
``HIER_ACTIVE_REFERENCE`` 这个原因码（`AS-07` 删除分类同款）定义。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Mapping, Sequence

#: `AS-35` 的 operation 白名单（`03` §244 原文：move/retire/restore/activate）
PREVIEW_OPERATIONS: frozenset[str] = frozenset(
    {"move_node", "retire_node", "restore_node", "activate_schema"}
)

#: 永久保留的根类型（`21` §13.2：根类型 ``library_root`` 永久保留、每库一根）
ROOT_TYPE_CODES: frozenset[str] = frozenset({"library_root"})


@dataclass
class Impact:
    """影响集结论。``executable=False`` 时 ``blocking_reasons`` 必须非空。"""

    affected_node_ids: list[str] = field(default_factory=list)
    active_refs: list[dict[str, Any]] = field(default_factory=list)
    blocking_refs: list[dict[str, Any]] = field(default_factory=list)
    blocking_reasons: list[dict[str, str]] = field(default_factory=list)
    config_problems: list[str] = field(default_factory=list)
    config_checks: list[str] = field(default_factory=list)
    scanned_nodes: int = 0
    executable: bool = True

    def block(self, code: str, message: str) -> None:
        self.blocking_reasons.append({"code": code, "message": message})

    def finish(self) -> "Impact":
        """收尾：兼容问题也要进 ``blocking_reasons``，否则前端看不到原因。"""
        for problem in self.config_problems:
            self.blocking_reasons.append(
                {"code": "HIER_INVALID_EDGE", "message": problem}
            )
        self.executable = not self.blocking_reasons
        return self

    def as_dict(self) -> dict[str, Any]:
        return {
            "affected_node_ids": self.affected_node_ids,
            "affected_count": len(self.affected_node_ids),
            "active_refs": self.active_refs,
            "blocking_refs": self.blocking_refs,
            "blocking_reasons": self.blocking_reasons,
            "config_compat": {
                "ok": not self.config_problems,
                "checks": self.config_checks,
                "problems": self.config_problems,
                "scanned_nodes": self.scanned_nodes,
            },
            "executable": self.executable,
        }


def _type_codes(definition: Mapping[str, Any] | None) -> set[str]:
    if not definition:
        return set()
    out: set[str] = set()
    for item in definition.get("types") or ():
        if isinstance(item, Mapping) and item.get("type_code"):
            out.add(str(item["type_code"]))
    return out


def _allowed_edges(definition: Mapping[str, Any] | None) -> set[tuple[str, str]]:
    if not definition:
        return set()
    out: set[tuple[str, str]] = set()
    for edge in definition.get("allowed_edges") or ():
        if isinstance(edge, (list, tuple)) and len(edge) == 2:
            out.add((str(edge[0]), str(edge[1])))
    return out


def _required_roles(definition: Mapping[str, Any] | None) -> dict[str, list[str]]:
    if not definition:
        return {}
    raw = definition.get("required_ancestor_roles") or {}
    return {
        str(k): [str(x) for x in (v or [])]
        for k, v in raw.items()
        if isinstance(v, (list, tuple))
    }


def check_edge(
    definition: Mapping[str, Any] | None, parent_type: str | None, child_type: str
) -> list[str]:
    """``allowed_edges`` 是否允许这条父子边。定义里没有该段则视为不限制。"""
    allowed = _allowed_edges(definition)
    if not allowed:
        return []
    if (str(parent_type), str(child_type)) not in allowed:
        return [f"配置不允许 {parent_type} → {child_type} 这条边"]
    return []


def check_ancestor_roles(
    definition: Mapping[str, Any] | None,
    child_type: str,
    ancestor_types: Sequence[str],
) -> list[str]:
    """``required_ancestor_roles``：某类型节点必须有指定类型的祖先。

    移动是最容易破坏它的操作——把 brand 挂到别的分支下，它的 company 祖先就没了。
    """
    required = _required_roles(definition).get(str(child_type)) or []
    missing = [role for role in required if role not in set(map(str, ancestor_types))]
    if missing:
        return [f"{child_type} 缺少必备祖先类型 {missing}"]
    return []


def compute_impact(
    *,
    operation: str,
    target_id: str,
    subtree_ids: Sequence[str] = (),
    active_refs: Sequence[dict[str, Any]] = (),
    definition: Mapping[str, Any] | None = None,
    target_type: str | None = None,
    target_status: str | None = None,
    is_root: bool = False,
    new_parent_id: str | None = None,
    new_parent_type: str | None = None,
    new_ancestor_types: Sequence[str] = (),
    library_types: Sequence[str] = (),
    library_edges: Sequence[tuple[str, str]] = (),
    schema_status: str | None = None,
    root_node_id: str | None = None,
    permission_ok: bool = True,
) -> Impact:
    """算出影响集四件套。**入参全部是已查回的事实**，本函数不读库。

    ``subtree_ids`` 对 move/retire/restore 是「目标 + 全部后代」；
    对 activate_schema 传空（它不改节点，只改配置解释）。
    ``root_node_id`` 是本库现有根节点（用于判「移到根」是否合法）。
    """
    impact = Impact(affected_node_ids=[str(n) for n in subtree_ids])

    if not permission_ok:
        # 权限不足不算「配置问题」，单独给原因码，前端才能提示去申请权限
        impact.block("AUTH_SCOPE_MISSING", "当前账号无权执行该结构变更")
        impact.finish()
        return impact

    if target_type is None:
        impact.block("HIER_TARGET_NOT_FOUND", "目标节点不存在或不在本库")
        impact.finish()
        return impact

    if operation == "move_node":
        if new_parent_id is None:
            impact.config_checks.append("root_type")
            if definition and str(target_type) not in ROOT_TYPE_CODES:
                impact.config_problems.append(
                    f"只有根类型 {sorted(ROOT_TYPE_CODES)} 可挂在库根下"
                )
            elif root_node_id is not None and str(root_node_id) != target_id:
                # 一库一树只有一根：唯一键会拒第二个根，别等数据库报错
                impact.config_problems.append("库内已有根节点，不能再挂第二个根")
        else:
            impact.config_checks.append("allowed_edges")
            impact.config_problems.extend(
                check_edge(definition, new_parent_type, target_type)
            )
            impact.config_checks.append("required_ancestor_roles")
            impact.config_problems.extend(
                check_ancestor_roles(definition, target_type, new_ancestor_types)
            )
        # 引用不阻断移动：node_id 不变，素材/知识仍归属同一节点
        impact.active_refs = [dict(r) for r in active_refs]

    elif operation == "retire_node":
        if is_root:
            impact.config_problems.append("根节点不能退役（一库一树的锚点）")
        impact.active_refs = [dict(r) for r in active_refs]
        # 退役使引用失去归属：必须先决定这些素材/知识/数字人迁到哪
        impact.blocking_refs = [dict(r) for r in active_refs]
        for ref in impact.blocking_refs:
            impact.block(
                "HIER_ACTIVE_REFERENCE",
                f"{ref['ref_kind']} {ref['ref_id']} 仍引用受影响节点 {ref['node_id']}",
            )

    elif operation == "restore_node":
        if str(target_status or "") != "retired":
            impact.block(
                "HIER_INVALID_EDGE",
                f"节点当前状态 {target_status} 不是 retired，无需恢复",
            )
        impact.config_checks.append("allowed_edges")
        impact.config_problems.extend(
            check_edge(definition, new_parent_type, target_type)
        )

    elif operation == "activate_schema":
        # 激活不改节点，但全库节点会按新定义重新解释：类型与边必须全部合法
        impact.affected_node_ids = []
        impact.scanned_nodes = len(library_types)
        impact.config_checks.extend(["schema_sealed", "types", "allowed_edges"])
        if schema_status is not None and str(schema_status) != "sealed":
            impact.config_problems.append(
                f"schema 状态为 {schema_status}，只有已封版(sealed)可激活"
            )
        declared = _type_codes(definition)
        if declared:
            undeclared = sorted({str(t) for t in library_types} - declared)
            if undeclared:
                impact.config_problems.append(
                    f"库内已有类型 {undeclared} 未在新 schema 的 types 中声明"
                )
            for parent_type, child_type in library_edges:
                impact.config_problems.extend(
                    check_edge(definition, str(parent_type), str(child_type))
                )

    else:  # pragma: no cover - 模型正则已挡，双保险
        impact.block("HIER_INVALID_EDGE", f"不支持的 operation {operation}")

    if target_id not in impact.affected_node_ids and operation != "activate_schema":
        # move/retire/restore 的影响集必须包含目标自己（闭包自引用行也算）
        impact.affected_node_ids.insert(0, str(target_id))

    return impact.finish()
