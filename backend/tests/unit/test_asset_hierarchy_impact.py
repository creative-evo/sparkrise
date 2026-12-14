"""`AS-34` 影响集计算 + ``preview_token`` 契约测试（纯逻辑，不连库）。

三层分工：
- 本文件：**算得对不对**（纯函数 / HMAC / 逐项比对）
- ``test_asset_routes.py``：**接线对不对**（路由有没有真的调用这些函数）
- 真库脚本：**查得对不对**（SQL 与闭包表是否一致）
"""

from __future__ import annotations

import inspect
from datetime import UTC, datetime, timedelta

import pytest

from sparkrise.common.contracts.errors import (
    ConflictError,
    ForbiddenError,
)
from sparkrise.modules.asset.application import hierarchy_preview as preview
from sparkrise.modules.asset.application.hierarchy_impact import (
    PREVIEW_OPERATIONS,
    ROOT_TYPE_CODES,
    compute_impact,
)

#: 默认 schema：库根 → 公司 → 品牌 → 产品（`21` §13.2 示意定义）
DEFINITION = {
    "schema_version": "business-hierarchy/v1",
    "types": [
        {"type_code": "library_root", "profile_kind": "generic"},
        {"type_code": "company", "profile_kind": "company"},
        {"type_code": "brand", "profile_kind": "brand"},
        {"type_code": "product", "profile_kind": "product"},
    ],
    "allowed_edges": [
        ["library_root", "company"],
        ["company", "brand"],
        ["brand", "product"],
    ],
    "required_ancestor_roles": {"brand": ["company"], "product": ["company", "brand"]},
}

KEY = b"unit-test-key"


# ---------------------------------------------------------------------------
# 一、payload_hash
# ---------------------------------------------------------------------------


class TestPayloadHash:
    def test_covers_every_field(self) -> None:
        """**每个字段都要进 hash**，否则预览后能偷偷改没被 hash 的字段。"""
        base = {"parent_node_id": "nod_a"}
        assert preview.payload_hash(base) != preview.payload_hash(
            {"parent_node_id": "nod_b"}
        )
        assert preview.payload_hash(base) != preview.payload_hash({})
        # 嵌套字段同样被覆盖
        nested = {"options": {"keep_children": True}}
        assert preview.payload_hash(nested) != preview.payload_hash(
            {"options": {"keep_children": False}}
        )

    def test_key_order_does_not_matter(self) -> None:
        a = {"parent_node_id": "x", "note": "n"}
        b = {"note": "n", "parent_node_id": "x"}
        assert preview.payload_hash(a) == preview.payload_hash(b)


# ---------------------------------------------------------------------------
# 二、令牌签发与校验
# ---------------------------------------------------------------------------


def _claims(**overrides: object) -> dict:
    claims = {
        "tenant_id": "tnt_1",
        "library_id": "lib_1",
        "actor_id": "acc_1",
        "operation": "move_node",
        "target_id": "nod_1",
        "payload": {"parent_node_id": "nod_2"},
        "payload_hash": preview.payload_hash({"parent_node_id": "nod_2"}),
        "expected_tree_revision": 7,
        "schema_id": "sch_1",
    }
    claims.update(overrides)
    return claims


def _expected(claims: dict) -> dict:
    return {
        "tenant_id": claims["tenant_id"],
        "library_id": claims["library_id"],
        "actor_id": claims["actor_id"],
        "operation": claims["operation"],
        "target_id": claims["target_id"],
        "payload_hash": claims["payload_hash"],
        "expected_tree_revision": claims["expected_tree_revision"],
    }


class TestPreviewToken:
    def test_ttl_is_ten_minutes(self) -> None:
        """契约原文「10 分钟 preview_token」。"""
        assert preview.PREVIEW_TTL_SECONDS == 600
        now = datetime(2026, 12, 11, 12, 0, tzinfo=UTC)
        _, expires_at = preview.sign_preview_token(_claims(), key=KEY, now=now)
        assert expires_at == now + timedelta(seconds=600)

    def test_roundtrip_keeps_claims(self) -> None:
        token, expires_at = preview.sign_preview_token(_claims(), key=KEY)
        claims = preview.open_preview_token(token, key=KEY)
        assert claims["operation"] == "move_node"
        assert claims["target_id"] == "nod_1"
        # payload 全文在令牌里：`31` 的 AS-35 入参不重报 payload
        assert claims["payload"] == {"parent_node_id": "nod_2"}
        assert claims["exp"] == int(expires_at.timestamp())

    def test_token_is_not_plaintext(self) -> None:
        """令牌不能是可读 JSON——否则客户端能看懂并手改字段。"""
        token, _ = preview.sign_preview_token(_claims(), key=KEY)
        assert token.startswith("v1.")
        assert "move_node" not in token
        assert "{" not in token

    def test_wrong_key_rejected(self) -> None:
        token, _ = preview.sign_preview_token(_claims(), key=KEY)
        with pytest.raises(ForbiddenError):
            preview.open_preview_token(token, key=b"another-key")

    def test_tampered_target_rejected(self) -> None:
        """改 ``target_id`` 必然破坏签名——「预览 A、执行 B」走不通。"""
        token, _ = preview.sign_preview_token(_claims(), key=KEY)
        head, body, sig = token.split(".")
        forged, _ = preview.sign_preview_token(_claims(target_id="nod_evil"), key=b"x")
        forged_body = forged.split(".")[1]
        with pytest.raises(ForbiddenError):
            preview.open_preview_token(f"{head}.{forged_body}.{sig}", key=KEY)

    def test_expired_rejected(self) -> None:
        now = datetime(2026, 12, 11, 12, 0, tzinfo=UTC)
        token, _ = preview.sign_preview_token(_claims(), key=KEY, now=now)
        with pytest.raises(ConflictError):
            preview.open_preview_token(
                token, key=KEY, now=now + timedelta(seconds=601)
            )
        # 599 秒时仍然有效
        assert preview.open_preview_token(
            token, key=KEY, now=now + timedelta(seconds=599)
        )["target_id"] == "nod_1"

    def test_garbage_token_rejected(self) -> None:
        for bad in ("", "v1.xxx", "v2.aaa.bbb", "a.b.c.d"):
            with pytest.raises(ForbiddenError):
                preview.open_preview_token(bad, key=KEY)

    def test_verify_claims_accepts_matching(self) -> None:
        claims = _claims()
        preview.verify_claims(claims, _expected(claims))

    @pytest.mark.parametrize(
        "field,bad",
        [
            ("tenant_id", "tnt_other"),  # 跨租户重放
            ("library_id", "lib_other"),  # 跨库重放
            ("actor_id", "acc_other"),  # A 预览、B 执行
            ("operation", "retire_node"),  # 预览移动、执行退役
            ("target_id", "nod_other"),  # 换目标
            ("payload_hash", "0" * 64),  # 偷改 payload
        ],
    )
    def test_verify_claims_rejects_each_mismatch(self, field: str, bad: str) -> None:
        """六项比对**逐项**都要有独立断言：少一项就是一个可利用的缺口。"""
        claims = _claims()
        expected = _expected(claims)
        expected[field] = bad
        with pytest.raises(ForbiddenError):
            preview.verify_claims(claims, expected)

    def test_verify_claims_rejects_stale_revision(self) -> None:
        claims = _claims()
        expected = _expected(claims)
        expected["expected_tree_revision"] = 8
        with pytest.raises(ConflictError):
            preview.verify_claims(claims, expected)

    def test_verify_claims_skips_none(self) -> None:
        """客户端没声明 operation/target 时不比对（它们由令牌给出）。"""
        claims = _claims()
        preview.verify_claims(
            claims,
            {"tenant_id": "tnt_1", "library_id": "lib_1", "actor_id": "acc_1",
             "operation": None, "target_id": None, "payload_hash": None},
        )


# ---------------------------------------------------------------------------
# 三、影响集
# ---------------------------------------------------------------------------


class TestComputeImpact:
    def test_whitelist_matches_contract(self) -> None:
        """`03` §244 白名单：move/retire/restore/activate_schema。"""
        assert PREVIEW_OPERATIONS == {
            "move_node",
            "retire_node",
            "restore_node",
            "activate_schema",
        }
        assert ROOT_TYPE_CODES == {"library_root"}

    def test_move_affects_whole_subtree(self) -> None:
        """移动要重建整棵子树的闭包边，所以影响集是**整个子树**。"""
        impact = compute_impact(
            operation="move_node",
            target_id="nod_brand",
            subtree_ids=["nod_brand", "nod_p1", "nod_p2"],
            definition=DEFINITION,
            target_type="brand",
            new_parent_id="nod_company2",
            new_parent_type="company",
            # 祖先链是**类型编码**（仓储查回的就是 node_type_code）
            new_ancestor_types=["library_root", "company"],
        )
        assert impact.affected_node_ids == ["nod_brand", "nod_p1", "nod_p2"]
        assert impact.executable is True
        assert impact.blocking_reasons == []

    def test_move_checks_allowed_edge(self) -> None:
        """配置不允许 product 直接挂 company → 不可执行，且原因要具体。"""
        impact = compute_impact(
            operation="move_node",
            target_id="nod_p1",
            subtree_ids=["nod_p1"],
            definition=DEFINITION,
            target_type="product",
            new_parent_id="nod_company",
            new_parent_type="company",
            new_ancestor_types=["library_root", "company"],
        )
        assert impact.executable is False
        assert any("company" in p and "product" in p for p in impact.config_problems)

    def test_move_checks_required_ancestor_roles(self) -> None:
        """brand 必须有 company 祖先：挪到根下就没了。"""
        impact = compute_impact(
            operation="move_node",
            target_id="nod_brand",
            subtree_ids=["nod_brand"],
            definition=DEFINITION,
            target_type="brand",
            new_parent_id=None,  # 移到根
        )
        assert impact.executable is False
        assert any("根类型" in p for p in impact.config_problems)

    def test_move_to_root_only_for_root_type(self) -> None:
        impact = compute_impact(
            operation="move_node",
            target_id="nod_root2",
            subtree_ids=["nod_root2"],
            definition=DEFINITION,
            target_type="library_root",
            new_parent_id=None,
        )
        assert impact.executable is True

    def test_move_to_root_blocked_when_root_exists(self) -> None:
        """一库一树只有一根：已有根时再挂一个根会被唯一键拒，预览就该拦。"""
        impact = compute_impact(
            operation="move_node",
            target_id="nod_root2",
            subtree_ids=["nod_root2"],
            definition=DEFINITION,
            target_type="library_root",
            new_parent_id=None,
            root_node_id="nod_root",
        )
        assert impact.executable is False
        assert any("根节点" in p for p in impact.config_problems)

    def test_move_reports_refs_but_does_not_block(self) -> None:
        """移动不换 node_id：素材仍归属同一节点，引用只报告不阻断。"""
        refs = [{"ref_kind": "asset", "ref_id": "ast_1", "node_id": "nod_brand"}]
        impact = compute_impact(
            operation="move_node",
            target_id="nod_brand",
            subtree_ids=["nod_brand"],
            active_refs=refs,
            definition=DEFINITION,
            target_type="brand",
            new_parent_id="nod_company",
            new_parent_type="company",
            new_ancestor_types=["library_root", "company"],
        )
        assert impact.executable is True
        assert len(impact.active_refs) == 1
        assert impact.blocking_refs == []

    def test_retire_blocked_by_active_reference(self) -> None:
        """有活跃引用时退役必须被阻断，并给出 ``blocking_refs``。"""
        refs = [
            {"ref_kind": "asset", "ref_id": "ast_1", "node_id": "nod_company"},
            {"ref_kind": "knowledge", "ref_id": "kno_1", "node_id": "nod_brand"},
        ]
        impact = compute_impact(
            operation="retire_node",
            target_id="nod_company",
            subtree_ids=["nod_company", "nod_brand"],
            active_refs=refs,
            definition=DEFINITION,
            target_type="company",
        )
        assert impact.executable is False
        assert len(impact.blocking_refs) == 2
        assert {r["code"] for r in impact.blocking_reasons} == {"HIER_ACTIVE_REFERENCE"}

    def test_retire_without_reference_is_executable(self) -> None:
        impact = compute_impact(
            operation="retire_node",
            target_id="nod_company",
            subtree_ids=["nod_company", "nod_brand"],
            definition=DEFINITION,
            target_type="company",
        )
        assert impact.executable is True
        assert impact.blocking_refs == []

    def test_retire_root_blocked(self) -> None:
        """一库一树的锚点不能退役，否则整库结构失去根。"""
        impact = compute_impact(
            operation="retire_node",
            target_id="nod_root",
            subtree_ids=["nod_root"],
            definition=DEFINITION,
            target_type="library_root",
            is_root=True,
        )
        assert impact.executable is False
        assert any("根节点" in p for p in impact.config_problems)

    def test_restore_requires_retired_status(self) -> None:
        impact = compute_impact(
            operation="restore_node",
            target_id="nod_brand",
            subtree_ids=["nod_brand"],
            definition=DEFINITION,
            target_type="brand",
            target_status="active",
        )
        assert impact.executable is False

    def test_restore_ok_when_retired(self) -> None:
        impact = compute_impact(
            operation="restore_node",
            target_id="nod_brand",
            subtree_ids=["nod_brand", "nod_p1"],
            definition=DEFINITION,
            target_type="brand",
            target_status="retired",
            new_parent_id="nod_company",
            new_parent_type="company",
        )
        assert impact.executable is True
        assert impact.affected_node_ids == ["nod_brand", "nod_p1"]

    def test_activate_schema_scans_whole_tree(self) -> None:
        """激活是「全树按新定义重新解释」，不合法就整批拒（不做部分激活）。"""
        impact = compute_impact(
            operation="activate_schema",
            target_id="nod_root",
            definition=DEFINITION,
            target_type="library_root",
            library_types=["library_root", "company", "brand", "region"],
            library_edges=[("library_root", "company"), ("company", "region")],
            schema_status="sealed",
        )
        assert impact.executable is False
        assert any("region" in p for p in impact.config_problems)
        assert impact.scanned_nodes == 4
        assert impact.affected_node_ids == []  # 不改节点

    def test_activate_schema_rejects_draft(self) -> None:
        impact = compute_impact(
            operation="activate_schema",
            target_id="nod_root",
            definition=DEFINITION,
            target_type="library_root",
            library_types=["library_root"],
            schema_status="draft",
        )
        assert impact.executable is False
        assert any("sealed" in p for p in impact.config_problems)

    def test_activate_schema_ok(self) -> None:
        impact = compute_impact(
            operation="activate_schema",
            target_id="nod_root",
            definition=DEFINITION,
            target_type="library_root",
            library_types=["library_root", "company", "brand", "product"],
            library_edges=[
                ("library_root", "company"),
                ("company", "brand"),
                ("brand", "product"),
            ],
            schema_status="sealed",
        )
        assert impact.executable is True
        assert impact.config_problems == []

    def test_missing_target_blocks(self) -> None:
        impact = compute_impact(operation="move_node", target_id="nod_ghost")
        assert impact.executable is False
        assert impact.blocking_reasons[0]["code"] == "HIER_TARGET_NOT_FOUND"

    def test_permission_denied_blocks(self) -> None:
        impact = compute_impact(
            operation="move_node",
            target_id="nod_brand",
            definition=DEFINITION,
            target_type="brand",
            permission_ok=False,
        )
        assert impact.executable is False
        assert impact.blocking_reasons[0]["code"] == "AUTH_SCOPE_MISSING"

    def test_impact_dict_shape(self) -> None:
        """``as_dict`` 的键就是契约要的四块，少一块前端就得自己猜。"""
        impact = compute_impact(
            operation="retire_node",
            target_id="nod_brand",
            subtree_ids=["nod_brand", "nod_p1"],
            definition=DEFINITION,
            target_type="brand",
        ).as_dict()
        assert impact["affected_count"] == 2
        assert set(impact) >= {
            "affected_node_ids",
            "affected_count",
            "active_refs",
            "blocking_refs",
            "blocking_reasons",
            "config_compat",
            "executable",
        }
        assert impact["config_compat"]["ok"] is True


# ---------------------------------------------------------------------------
# 四、不碰数据库
# ---------------------------------------------------------------------------


class TestLayering:
    def test_impact_module_has_no_sql(self) -> None:
        """影响集计算是纯函数：一行 SQL 都不该有（否则没法单测）。"""
        src = inspect.getsource(compute_impact)
        for forbidden in ("SELECT ", "INSERT ", "UPDATE ", "DELETE ", "session"):
            assert forbidden not in src, forbidden

    def test_token_module_has_no_sql(self) -> None:
        src = inspect.getsource(preview)
        assert "SELECT " not in src
