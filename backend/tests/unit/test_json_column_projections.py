"""JSON 列投影：**用 JSON 字符串造数据**的回归测试。

## 这个文件存在的理由

`test_list_pagination_shape.py` 的 sqlite 替身里有一段 ``_decode_row``：
它把 ``scenes`` / ``content_style`` 等列 ``json.loads`` 成对象后再交给 route，
注释还写着「MySQL 驱动会把 JSON 读成已解析对象」。**这句是错的**：
``asyncmy`` 在 ``text()`` 查询下把 ``json`` 列原样返回成 ``str``。

于是替身喂给 route 的是 ``dict``，而线上喂的是 ``str``——
``dict("...")`` 抛 ``ValueError`` → 500 E0006，2500+ 测试全绿。

本文件反过来做：**列值是 JSON 字符串**（asyncmy 的真实形状），
断言投影函数不崩且值正确。替身与真实驱动行为一致，才可能抓到这类缺陷。
"""

from __future__ import annotations

import json
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import pytest

from sparkrise.modules.asset.api.routes import avatars, brands, hierarchy
from sparkrise.modules.plan.api.routes import plans
from sparkrise.modules.production.api.routes import tasks as prod_tasks

_NOW = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)


def _plan_row() -> dict[str, Any]:
    """模拟 ``SELECT ... FROM plan_plan`` 经 asyncmy 返回的一行。

    JSON 列是**字符串**（``'["露营"]'``），不是 list/dict。
    """
    return {
        "plan_id": "p-1",
        "tenant_id": "t-1",
        "product_stage": "launch",
        "audience": "25-35 岁新手妈妈",
        "scenes": '["露营", "城市通勤"]',
        "selling_points": '["轻量"]',
        "content_style": '{"tone": "真诚", "length": "60s"}',
        "platforms": '["douyin", "xhs"]',
        "plan_period": "2026-12",
        "period_start": None,
        "period_end": None,
        "status": "draft",
        "budget": None,
        "pricing_currency": "CNY",
        "knowledge_ids": '["kn-1"]',
        # LONGTEXT 自由文本：**不能**当 JSON 解析，原样返回
        "brand_constraints": "禁用竞品名；不出现医疗断言",
        "custom_fields": '{"promo_code": "SR10"}',
        "workflow_run_id": None,
        "revision": 1,
        "confirmed_at": None,
        "created_at": _NOW,
        "updated_at": _NOW,
    }


def _brand_row() -> dict[str, Any]:
    return {
        "brand_id": "b-1",
        "slogan": "让露营轻一点",
        "tone_tags": '["真诚", "克制"]',
        "target_audience": "新手妈妈",
        "banned_words": '{"zh": ["最", "第一"], "en": ["best"]}',
        "brand_colors": '["#112233", "#445566"]',
        "font_spec": "思源黑体",
        "logo_rules": '{"min_width": 120, "safe_area": 0.1}',
        "auth_channels": '["douyin"]',
        "industry": "户外",
        "revision": 3,
        "created_at": _NOW,
        "updated_at": _NOW,
    }


def _avatar_row() -> dict[str, Any]:
    return {
        "avatar_id": "av-1",
        "library_id": "lib-1",
        "business_node_id": "n-1",
        "avatar_name": "小野",
        "params": '{"voice": "warm", "speed": 1.05}',
        "params_schema_version": "v1",
        "params_hash": b"\x00" * 32,
        "auth_expire": _NOW,
        "channels": '["douyin", "xhs"]',
        "copyright": "自有",
        "status": "active",
        "rights_status": "cleared",
        "license_evidence_object_id": "obj-1",
        "revision": 2,
        "created_at": _NOW,
        "updated_at": _NOW,
    }


class TestPlanView:
    def test_json_string_columns_do_not_crash(self) -> None:
        """PL-01 列表投影：修复前这里抛 ``ValueError`` → 500 E0006。"""
        view = plans._plan_view(_plan_row())
        assert view.scenes == ["露营", "城市通勤"]
        assert view.selling_points == ["轻量"]
        assert view.content_style == {"tone": "真诚", "length": "60s"}
        assert view.platforms == ["douyin", "xhs"]
        assert view.knowledge_ids == ["kn-1"]
        assert view.custom_fields == {"promo_code": "SR10"}

    def test_longtext_brand_constraints_is_not_json_parsed(self) -> None:
        """``brand_constraints`` 是 LONGTEXT 自由文本，必须原样透出。"""
        view = plans._plan_view(_plan_row())
        assert view.brand_constraints == "禁用竞品名；不出现医疗断言"

    def test_already_decoded_row_still_works(self) -> None:
        """仓储 ``get()`` 会先解码；两种形状都得能吃。"""
        row = _plan_row()
        row["scenes"] = ["露营"]
        row["content_style"] = {"tone": "真诚"}
        row["custom_fields"] = {}
        view = plans._plan_view(row)
        assert view.scenes == ["露营"]
        assert view.content_style == {"tone": "真诚"}
        assert view.custom_fields == {}


class TestBrandView:
    def test_json_string_columns_do_not_crash(self) -> None:
        view = brands._brand_view(_brand_row(), 7)
        assert view.tone_tags == ["真诚", "克制"]
        assert view.banned_words_zh == ["最", "第一"]
        assert view.banned_words_en == ["best"]
        assert view.brand_colors == ["#112233", "#445566"]
        assert view.logo_rules == {"min_width": 120, "safe_area": 0.1}
        assert view.auth_channels == ["douyin"]
        assert view.tree_revision == 7

    def test_banned_words_are_not_split_into_characters(self) -> None:
        """老写法 ``{"zh": list("...")}`` 会把整个 JSON 文本拆成字符。"""
        view = brands._brand_view(_brand_row(), None)
        assert view.banned_words_zh == ["最", "第一"]
        # 逐字符退化会得到 '{' '"' 'z' 'h' ... 之类的单字符
        assert not any(ch in view.banned_words_zh for ch in '{}[]",:')

    def test_legacy_array_banned_words_treated_as_zh(self) -> None:
        row = _brand_row()
        row["banned_words"] = '["最", "第一"]'
        view = brands._brand_view(row, None)
        assert view.banned_words_zh == ["最", "第一"]
        assert view.banned_words_en == []


class TestAvatarView:
    def test_json_string_columns_do_not_crash(self) -> None:
        view = avatars._avatar_view(_avatar_row())
        assert view.params == {"voice": "warm", "speed": 1.05}
        assert view.channels == ["douyin", "xhs"]


class TestHierarchyViews:
    def test_node_attributes_from_json_string(self) -> None:
        row = {
            "node_id": "n-1",
            "library_id": "lib-1",
            "parent_node_id": None,
            "node_type_code": "brand",
            "display_name": "主品牌",
            "profile_kind": "brand",
            "attributes": '{"region": "华东"}',
            "sort_order": 1,
            "revision": 4,
        }
        view = hierarchy._node_view(row, 9)
        assert view.attributes == {"region": "华东"}
        assert view.tree_revision == 9

    def test_schema_definition_from_json_string(self) -> None:
        row = {
            "schema_id": "hs-1",
            "version_no": 2,
            "status": "sealed",
            "definition": '{"levels": [{"code": "brand"}]}',
            "definition_hash": b"\x01" * 32,
            "sealed_at": _NOW,
            "revision": 2,
        }
        view = hierarchy._schema_view(row)
        assert view.definition == {"levels": [{"code": "brand"}]}


class TestProductionTaskDetail:
    def test_json_string_columns_do_not_crash(self) -> None:
        row = {
            "task_id": "gt-1",
            "workflow_run_id": "run-1",
            "content_id": "c-1",
            "mode": "real_first",
            "ratio": "9:16",
            "voice": None,
            "bgm": None,
            "target_duration": 30,
            "material_preference": "real_first",
            "avatar_id": None,
            "knowledge_ids": '["kn-1", "kn-2"]',
            "status": "generating",
            "progress": 10,
            "error_code": None,
            "audit_status": "pending",
            "billing_command_id": None,
            "points_reservation_id": "res-1",
            "cost_points": 12,
            "artifact_id": None,
            "script_revision_ref": "srv-1",
            "input_hash": b"\x02" * 32,
            "model_version_id": "mv-1",
            "script_snapshot": '{"title": "开场 3 秒钩子"}',
            "source_snapshot": '{"plan_id": "p-1"}',
            "revision": 1,
            "created_at": _NOW,
            "finished_at": None,
        }
        view = prod_tasks._detail(row)
        assert view.knowledge_ids == ["kn-1", "kn-2"]
        assert view.script_snapshot == {"title": "开场 3 秒钩子"}
        assert view.source_snapshot == {"plan_id": "p-1"}
        assert view.billing_state == "reserved"


# ---------------------------------------------------------------------------
# 端到端回归：真 route 函数 + **返回字符串列的替身**（对齐 asyncmy 行为）
# ---------------------------------------------------------------------------


class _RawResult:
    """``mappings()`` 返回的映射序列：**原样返回**，不做类型回转。

    这正是 asyncmy + ``text()`` 的真实行为。
    """

    def __init__(self, rows: list[dict[str, Any]]) -> None:
        self._rows = rows

    def mappings(self) -> "_RawResult":
        return self

    def all(self) -> list[dict[str, Any]]:
        return self._rows

    def first(self) -> dict[str, Any] | None:
        return self._rows[0] if self._rows else None


class _RawSession:
    def __init__(self, rows: list[dict[str, Any]]) -> None:
        self._rows = rows
        self.seen_sql: list[str] = []

    async def execute(self, clause: Any, params: dict[str, Any] | None = None) -> _RawResult:
        self.seen_sql.append(getattr(clause, "text", None) or str(clause))
        return _RawResult(self._rows)

    async def commit(self) -> None:
        return None


def _fake_request(tenant_id: str = "t-1") -> Any:
    inner = SimpleNamespace(tenant_id=tenant_id, workspace_id="w-1", library_id="lib-1")
    actor = SimpleNamespace(
        actor_id="acc-1", scope=inner, capabilities=["plan_manage"]
    )
    return SimpleNamespace(
        state=SimpleNamespace(auth=SimpleNamespace(actor=actor)),
        app=SimpleNamespace(
            state=SimpleNamespace(sr=SimpleNamespace(engine=object()))
        ),
    )


class TestListPlansEndpoint:
    """`PL-01` ``GET /plan/plans``：**选择项目内其它 SQL 执行路径**也要过。"""

    async def test_list_returns_decoded_items(self, monkeypatch) -> None:
        session = _RawSession([_plan_row()])

        @asynccontextmanager
        async def scope(_engine: Any):
            yield session

        monkeypatch.setattr(plans, "session_scope", scope)

        page = await plans.list_plans(
            _fake_request(), limit=10, status=None, cursor=None
        )
        assert len(page.items) == 1
        item = page.items[0]
        assert item.content_style == {"tone": "真诚", "length": "60s"}
        assert item.scenes == ["露营", "城市通勤"]
        assert item.custom_fields == {"promo_code": "SR10"}

    async def test_route_sql_selects_json_columns(self, monkeypatch) -> None:
        """守卫测试：route 的 SQL 里出现 JSON 列，就必须有对应解码。"""
        session = _RawSession([])

        @asynccontextmanager
        async def scope(_engine: Any):
            yield session

        monkeypatch.setattr(plans, "session_scope", scope)
        await plans.list_plans(_fake_request(), limit=10, status=None, cursor=None)
        sql = session.seen_sql[0]
        for col in ("scenes", "content_style", "custom_fields", "knowledge_ids"):
            assert col in sql, f"SQL 不再选 {col}，本回归测试需同步"


def test_documented_failure_mode_is_real() -> None:
    """钉住历史缺陷的形状：``dict(<json 字符串>)`` 必抛 ``ValueError``。

    这条不测产品代码，而是防止有人把「字符串 → dict」的说法当成讹传。
    """
    with pytest.raises(ValueError):
        dict('{"tone": "真诚"}')
    # ``list(str)`` 不抛错，但得到字符列表
    assert list('["露营"]')[:2] == ["[", '"']
    assert json.loads('["露营"]') == ["露营"]
