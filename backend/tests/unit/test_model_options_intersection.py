"""`AS-21` 模型选项：**目录 ∩ 准入策略**的真执行测试。

## 这份文件守的是什么

`AS-21`（`03:71`）要求「AI 目录能力与 asset 选用权限**交集**」。
这条规则有三个各自会出事的错法，都是本文件要拦的：

| 错法 | 症状 | 守它的测试 |
| --- | --- | --- |
| 直接返回准入策略（不查目录） | 用户能选到已下线/未上架的模型，提交时才失败 | `test_model_not_in_catalog_is_dropped` |
| 返回整个目录（不查策略） | 越过租户选用权限，等于把目录当授权 | `test_model_without_policy_is_dropped` |
| 停用的策略仍算数 | 「停用」永远不生效 | `test_disabled_policy_is_dropped` |
| 一律 503 | 「管理员还没配策略」看起来像「服务挂了」 | `test_empty_result_is_200_not_503` |

## 怎么在没 MySQL 的环境里真跑

沿用 ``_sqlite_session`` 的 harness：表结构从 ``db/ddl-DB-0*.sql`` 转出来喂
stdlib ``sqlite3``（列名写错直接 ``no such column``），把路由与适配器
**原样 import 进来真调**；唯一替身是 ``session_scope``。

``ai_model_version`` 与 ``asset_model_access_policy`` 是**两个模块的表**，
但在这里同库只是**测试环境**——生产代码里 asset 侧一行 ``ai_`` 表 SQL 都没有，
由 ``tests/architecture/test_module_boundary.py`` 与
``test_asset_routes.py::test_as21_is_no_longer_a_503`` 共同守着。
"""

from __future__ import annotations

import asyncio
import inspect
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import pytest

from sparkrise.common.contracts.errors import DependencyUnavailableError, ReasonCode
from sparkrise.modules.ai.infrastructure.adapters import model_catalog as catalog_mod
from sparkrise.modules.ai.infrastructure.adapters.model_catalog import (
    AiModelCatalogAdapter,
)
from sparkrise.modules.ai.application.ports.model_catalog import PublicModelView
from sparkrise.modules.asset.api.routes import models as models_route
from sparkrise.modules.asset.application.queries.model_options import (
    ModelOption,
    pick_default_model,
    policy_revision,
    select_model_options,
)

from tests.unit._sqlite_session import SqliteDB, SqliteSession

TENANT = "tnt_test"
OTHER_TENANT = "tnt_other"
LIBRARY = "lib_test"
SCOPE_KEY = f"library:{LIBRARY}"
STAGE = "production"
NOW = datetime(2026, 12, 12, 3, 0, 0, tzinfo=UTC)

TABLES = ("ai_model_version", "asset_model_access_policy")


# ---------------------------------------------------------------------------
# harness
# ---------------------------------------------------------------------------


def _db() -> SqliteDB:
    db = SqliteDB(TABLES)
    db.conn.commit()
    return db


def _factory(db: SqliteDB):
    """``session_scope(engine)`` 的替身：每次一个新会话，共享同一连接。"""

    @asynccontextmanager
    async def _cm():
        session = SqliteSession(db.conn)
        try:
            yield session
        except Exception:
            await session.rollback()
            raise

    def _scope(_engine):
        return _cm()

    return _scope


def _run(coro):
    return asyncio.run(coro)


def _seed_model(
    db: SqliteDB,
    *,
    mvid: str,
    display_name: str,
    status: str = "active",
    scope_key: str = "platform",
    owner_tenant_id: str | None = None,
) -> None:
    """``ai_model_version`` 的必填列全部给上（NOT NULL 少一列就 no such column）。"""
    db.seed(
        "ai_model_version",
        model_version_id=mvid,
        catalog_scope="global" if scope_key == "platform" else "tenant",
        owner_tenant_id=owner_tenant_id,
        scope_key=scope_key,
        legacy_model_id=None,
        provider_code="openai",
        model_code=mvid,
        version_tag="v1",
        capabilities="{}",
        input_schema_version="v1",
        pricing='{"unit_points": 1}',
        currency="CNY",
        region_policy="{}",
        status=status,
        created_at=NOW,
        updated_at=NOW,
        revision=1,
        provider_account_ref=None,
        adapter_type="openai_compatible",
        adapter_key="k1",
        adapter_config="{}",
        display_name=display_name,
    )
    db.conn.commit()


def _seed_policy(
    db: SqliteDB,
    *,
    pid: str,
    mvid: str,
    enabled: bool = True,
    stage: str = STAGE,
    is_default: bool = False,
    revision: int = 1,
    tenant_id: str = TENANT,
    scope_key: str = SCOPE_KEY,
) -> None:
    db.seed(
        "asset_model_access_policy",
        policy_id=pid,
        tenant_id=tenant_id,
        workspace_id="ws_1",
        library_id=LIBRARY,
        model_version_id=mvid,
        stage=stage,
        enabled=1 if enabled else 0,
        budget_policy_ref=None,
        policy_version=1,
        scope_key=scope_key,
        created_at=NOW,
        updated_at=NOW,
        revision=revision,
        is_default=1 if is_default else 0,
        default_stage=stage if is_default else None,
        business_node_id=None,
    )
    db.conn.commit()


def _request(*, caps: tuple[str, ...] = ("asset_manage",), ports: Any = None):
    actor = SimpleNamespace(
        actor_id="acc_1",
        scope=SimpleNamespace(
            tenant_id=TENANT, workspace_id="ws_1", library_id=LIBRARY
        ),
        capabilities=caps,
    )
    return SimpleNamespace(
        state=SimpleNamespace(auth=SimpleNamespace(actor=actor)),
        app=SimpleNamespace(
            state=SimpleNamespace(
                sr=SimpleNamespace(engine=object(), ports=ports)
            )
        ),
        headers={},
    )


def _patch(monkeypatch: pytest.MonkeyPatch, db: SqliteDB) -> None:
    factory = _factory(db)
    monkeypatch.setattr(models_route, "session_scope", factory, raising=True)
    monkeypatch.setattr(catalog_mod, "session_scope", factory, raising=True)


def _call(db: SqliteDB, monkeypatch: pytest.MonkeyPatch, stage: str = STAGE):
    _patch(monkeypatch, db)
    catalog = AiModelCatalogAdapter(object())  # engine 被替身忽略
    request = _request(ports=SimpleNamespace(model_catalog=catalog))
    return _run(models_route.list_model_options(request, stage))


# ---------------------------------------------------------------------------
# 一、纯函数：交集规则
# ---------------------------------------------------------------------------


def _m(mvid: str, name: str, status: str = "active") -> PublicModelView:
    return PublicModelView(model_version_id=mvid, display_name=name, status=status)


def _p(mvid: str, *, enabled: bool = True, is_default: bool = False, rev: int = 1):
    return {
        "model_version_id": mvid,
        "stage": STAGE,
        "enabled": enabled,
        "is_default": is_default,
        "revision": rev,
    }


class TestIntersectionRules:
    """四个集合运算规则（不碰 DB，纯函数）。"""

    def test_only_both_sides_survive(self) -> None:
        out = select_model_options(
            catalog=[_m("mver_a", "A"), _m("mver_b", "B")],
            policies=[_p("mver_a"), _p("mver_x")],  # x 目录里没有
            stage=STAGE,
        )
        assert [o.model_version_id for o in out] == ["mver_a"]

    def test_model_not_in_catalog_is_dropped(self) -> None:
        """策略里有、目录里没有 → 不能出现（否则用户选了才失败）。"""
        out = select_model_options(
            catalog=[_m("mver_a", "A")],
            policies=[_p("mver_a"), _p("mver_gone")],
            stage=STAGE,
        )
        assert "mver_gone" not in {o.model_version_id for o in out}

    def test_model_without_policy_is_dropped(self) -> None:
        """目录里有、该租户没选用 → 不能出现（否则等于把目录当授权）。"""
        out = select_model_options(
            catalog=[_m("mver_a", "A"), _m("mver_free", "Free")],
            policies=[_p("mver_a")],
            stage=STAGE,
        )
        assert "mver_free" not in {o.model_version_id for o in out}

    def test_disabled_policy_is_dropped(self) -> None:
        """``enabled=False`` 等于把权限收回，不能再出现在可选列表里。"""
        out = select_model_options(
            catalog=[_m("mver_a", "A")],
            policies=[_p("mver_a", enabled=False)],
            stage=STAGE,
        )
        assert out == []

    def test_non_active_catalog_status_is_dropped(self) -> None:
        """``draft``/``retired``/``disabled`` 都不是「可用」。"""
        out = select_model_options(
            catalog=[
                _m("mver_a", "A"),
                _m("mver_draft", "D", status="draft"),
                _m("mver_retired", "R", status="retired"),
            ],
            policies=[_p("mver_a"), _p("mver_draft"), _p("mver_retired")],
            stage=STAGE,
        )
        assert {o.model_version_id for o in out} == {"mver_a"}

    def test_output_follows_catalog_order(self) -> None:
        """输出顺序跟目录走：同一份数据两次打开顺序必须一致。"""
        out = select_model_options(
            catalog=[_m("mver_b", "B"), _m("mver_a", "A")],
            policies=[_p("mver_a"), _p("mver_b")],
            stage=STAGE,
        )
        assert [o.model_version_id for o in out] == ["mver_b", "mver_a"]

    def test_stage_is_the_requested_one(self) -> None:
        out = select_model_options(
            catalog=[_m("mver_a", "A")], policies=[_p("mver_a")], stage="draft"
        )
        assert out[0].stage == "draft"


class TestDefaultAndRevision:
    """默认值必须在交集内挑；revision 取策略集合最大值。"""

    def test_default_must_be_available(self) -> None:
        options = [ModelOption("mver_a", "A", STAGE, True)]
        # 默认标在一个已不在结果里的模型上 → 不能被选成默认
        assert pick_default_model(options, [_p("mver_gone", is_default=True)]) is None

    def test_default_is_picked_when_available(self) -> None:
        options = [
            ModelOption("mver_a", "A", STAGE, True),
            ModelOption("mver_b", "B", STAGE, True),
        ]
        assert pick_default_model(options, [_p("mver_b", is_default=True)]) == "mver_b"

    def test_multiple_defaults_are_deterministic(self) -> None:
        options = [
            ModelOption("mver_b", "B", STAGE, True),
            ModelOption("mver_a", "A", STAGE, True),
        ]
        rows = [_p("mver_b", is_default=True), _p("mver_a", is_default=True)]
        assert pick_default_model(options, rows) == "mver_a"
        assert pick_default_model(options, list(reversed(rows))) == "mver_a"

    def test_revision_is_max(self) -> None:
        assert policy_revision([_p("a", rev=3), _p("b", rev=7)]) == 7
        assert policy_revision([]) == 0


# ---------------------------------------------------------------------------
# 二、真 SQL：路由 + 适配器 + 仓储
# ---------------------------------------------------------------------------


class TestRouteAgainstSql:
    """路由端到端（sqlite 真执行 SQL）。"""

    def test_only_intersection_is_returned(self, monkeypatch) -> None:
        db = _db()
        _seed_model(db, mvid="mver_ok", display_name="可用模型")
        _seed_model(db, mvid="mver_nopolicy", display_name="没配策略")
        _seed_model(db, mvid="mver_off", display_name="被停用")
        _seed_model(db, mvid="mver_retired", display_name="已退役", status="retired")
        _seed_policy(db, pid="pol_1", mvid="mver_ok", revision=4)
        _seed_policy(db, pid="pol_2", mvid="mver_off", enabled=False)
        _seed_policy(db, pid="pol_3", mvid="mver_retired")

        result = _call(db, monkeypatch)

        assert result.stage == STAGE
        assert [i.model_version_id for i in result.items] == ["mver_ok"]
        assert result.items[0].display_name == "可用模型"  # 来自目录，不是 id 冒充
        assert result.revision == 4

    def test_model_not_in_catalog_is_dropped(self, monkeypatch) -> None:
        """准入策略留着但目录已删除 → 结果里不能有它。"""
        db = _db()
        _seed_model(db, mvid="mver_ok", display_name="可用模型")
        _seed_policy(db, pid="pol_1", mvid="mver_ok")
        _seed_policy(db, pid="pol_2", mvid="mver_ghost")  # 目录里没有

        result = _call(db, monkeypatch)

        assert [i.model_version_id for i in result.items] == ["mver_ok"]

    def test_other_tenant_private_catalog_is_invisible(self, monkeypatch) -> None:
        """别的租户的私有目录不能出现在结果里（越权 + 泄露模型名）。"""
        db = _db()
        _seed_model(db, mvid="mver_mine", display_name="平台模型")
        _seed_model(
            db,
            mvid="mver_theirs",
            display_name="别家私有模型",
            scope_key=f"tenant:{OTHER_TENANT}",
            owner_tenant_id=OTHER_TENANT,
        )
        _seed_policy(db, pid="pol_1", mvid="mver_mine")
        _seed_policy(db, pid="pol_2", mvid="mver_theirs")

        result = _call(db, monkeypatch)

        assert [i.model_version_id for i in result.items] == ["mver_mine"]

    def test_tenant_private_catalog_is_visible_to_its_owner(self, monkeypatch) -> None:
        db = _db()
        _seed_model(
            db,
            mvid="mver_own",
            display_name="本租户私有模型",
            scope_key=f"tenant:{TENANT}",
            owner_tenant_id=TENANT,
        )
        _seed_policy(db, pid="pol_1", mvid="mver_own")

        result = _call(db, monkeypatch)

        assert [i.model_version_id for i in result.items] == ["mver_own"]

    def test_other_stage_policy_is_not_mixed_in(self, monkeypatch) -> None:
        db = _db()
        _seed_model(db, mvid="mver_a", display_name="A")
        _seed_policy(db, pid="pol_1", mvid="mver_a", stage="draft")

        result = _call(db, monkeypatch, stage="production")

        assert result.items == []

    def test_empty_result_is_200_not_503(self, monkeypatch) -> None:
        """目录空 + 策略空 → **空集合**，不是 503。

        这是本接口上一版的核心缺陷：无条件 503 让「还没配策略」
        看起来像「服务挂了」。
        """
        db = _db()

        result = _call(db, monkeypatch)

        assert result.items == []
        assert result.default_model_version_id is None
        assert result.revision == 0
        assert result.stage == STAGE

    def test_default_returned_only_when_available(self, monkeypatch) -> None:
        db = _db()
        _seed_model(db, mvid="mver_a", display_name="A")
        _seed_policy(db, pid="pol_1", mvid="mver_a", is_default=True)

        assert _call(db, monkeypatch).default_model_version_id == "mver_a"

        db2 = _db()
        _seed_model(db2, mvid="mver_a", display_name="A")
        _seed_policy(db2, pid="pol_1", mvid="mver_a", is_default=True)
        _seed_policy(db2, pid="pol_2", mvid="mver_gone", is_default=True, revision=2)
        # mver_gone 不在目录 → 默认只能落到 mver_a 上，不能指向选不到的模型
        assert _call(db2, monkeypatch).default_model_version_id == "mver_a"


class TestPortNotAssembled:
    """端口未装配 = 真的依赖不可用 → 503 ``E0007``。"""

    def test_missing_port_raises_503(self, monkeypatch) -> None:
        db = _db()
        _patch(monkeypatch, db)
        request = _request(ports=None)

        with pytest.raises(DependencyUnavailableError) as err:
            _run(models_route.list_model_options(request, STAGE))

        assert err.value.code.value == "E0007"
        assert err.value.http_status == 503
        # 依赖未装配 ≠ 策略未配置：reason 必须是 DEPENDENCY_TIMEOUT，
        # 否则前端会提示「请管理员配置准入策略」，把排查方向带偏
        assert err.value.data.reason == ReasonCode.DEPENDENCY_TIMEOUT

    def test_build_ports_assembles_catalog_port(self) -> None:
        """装配点只有一个（``app/ports.py``），路由不自己 ``new`` 适配器。"""
        from sparkrise.app.ports import Ports, build_ports
        from sparkrise.modules.ai.application.ports.model_catalog import (
            AiModelCatalogPort,
        )

        ports = build_ports(object())

        assert isinstance(ports, Ports)
        assert isinstance(ports.model_catalog, AiModelCatalogPort)


class TestAdapterSql:
    """适配器：只读、只三列、只 ``active``。"""

    def test_selects_only_public_columns(self) -> None:
        src = inspect.getsource(AiModelCatalogAdapter.list_public_models)
        assert "SELECT model_version_id, display_name, status" in src
        assert "SELECT *" not in src
        # 凭据/成本口径不许出这个端口
        for forbidden in ("pricing", "provider_account_ref", "adapter_config"):
            assert forbidden not in src.split("SELECT")[1].split("FROM")[0]

    def test_only_active_models(self) -> None:
        src = inspect.getsource(AiModelCatalogAdapter.list_public_models)
        assert "status = 'active'" in src
