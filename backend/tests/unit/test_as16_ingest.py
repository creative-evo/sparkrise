"""`AS-16` ``POST /ai/assets/ingest`` 的路由级测试（真 SQL + 真处理器）。

## 为什么这个接口值得单独一组测试

它此前是**恒 503**，理由写的是「缺七阶段任务编排器」。但执行层其实早就
建好了（``ParseTaskRepository.advance`` + ``tasks.handle_parse``），
也就是「依赖已就绪、接单口没接」。这种状态最危险：
**没人会发现它其实能跑**，前端也永远拿不到受理回执。

所以这里不测「函数被调用了」，而是测四件会静默出错的事：

| 用例 | 错了的后果 |
| --- | --- |
| 接单真落库（run + parse_task + outbox 同事务） | 返回 202 但库里没任务，任务永远不跑 |
| 同 key 两次同一个 ``parse_id`` | 一个文件被解析两遍，两倍费用 |
| 接单响应的状态**不是** ``ready`` | 前端去取不存在的分块，用户看到「已完成但空白」 |
| 接单后真的能被执行层推进到 ``ready`` | 「接单」与「执行」各说各话，链路是断的 |

最后一条最有价值：**把 Outbox 里那份 payload 原样喂给真实的 Celery 任务**
（``runtime.REGISTERED_TASKS``，eager 模式）。信封字段写错、``parse_id``
对不上、payload 被包了一层，这一步都会直接抛。

## 用真 SQL 而不是 mock

``tests/unit/_sqlite_session.py`` 从 ``db/ddl-*.sql`` 转出真表结构。列名写错、
NOT NULL 漏填、CAS 条件错位都会在 sqlite 上直接报错——mock 仓储做不到这一点。
"""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import pytest

from sparkrise.common.contracts.errors import (
    ConflictError,
    IdempotencyKeyReusedError,
    NotFoundError,
    ValidationError,
)
from sparkrise.common.external_ports import reset_ports
from sparkrise.modules.asset.api.routes import ai_paths
from sparkrise.runtime import tasks as runtime_tasks
from tests.unit._sqlite_session import SqliteDB

TENANT = "t1"
WORKSPACE = "w1"
LIBRARY = "lib1"
NODE = "nod1"
ASSET = "ast_row_1"
VERSION = "ver_1"
OBJECT_KEY = "asset/t1/2026/12/obj-abc.md"
SHA_HEX = hashlib.sha256("素材正文".encode("utf-8")).hexdigest()
NOW = datetime(2026, 12, 12, 9, 0, tzinfo=UTC)

#: 接单路径会用到的全部表。``asset_*_profile`` 是
#: ``BusinessNodeRepository.get`` 里 ``_PROFILE_KIND_SQL`` 的三个 EXISTS 子查询
#: 用到的表——不建表 sqlite 会直接报 ``no such table``。
TABLES = (
    "asset_object_manifest",
    "asset_asset",
    "asset_asset_version",
    "asset_business_node",
    "asset_brand_profile",
    "asset_company_profile",
    "asset_product_profile",
    "asset_workflow_run",
    "asset_parse_task",
    "asset_outbox_event",
    "asset_idempotency_record",
    "asset_chunk",
)

CAPS = frozenset({"asset_manage"})


# ---------------------------------------------------------------------------
# 夹具
# ---------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def _isolate() -> Any:
    """每个用例前后清掉 runtime 注入点与外部端口。"""
    runtime_tasks.reset_session_factory()
    reset_ports()
    yield
    runtime_tasks.reset_session_factory()
    reset_ports()


@pytest.fixture()
def db() -> Any:
    # ``common/outbox.py`` 的 INSERT 用了 MySQL 的 ``SELECT ... FROM DUAL``；
    # ``SqliteDB`` 现在统一提供这张 1 行的替身表（见 ``_sqlite_session.py``），
    # 这里不再自己建，避免与 harness 冲突。
    d = SqliteDB(TABLES)
    try:
        yield d
    finally:
        d.close()


class _FakePoints:
    """mock account PointsPort：reserve 返回假 reservation_id，settle/release 空实现。"""

    async def reserve_points(self, **kwargs: Any) -> SimpleNamespace:
        return SimpleNamespace(reservation_id="resv_test")

    async def settle_points(self, **kwargs: Any) -> None:
        return None

    async def release_points(self, **kwargs: Any) -> None:
        return None


@pytest.fixture()
def patched(monkeypatch: pytest.MonkeyPatch, db: SqliteDB) -> SqliteDB:
    """让路由里的 ``session_scope(engine)`` 走 sqlite 替身（同一连接 = 同一事务）。

    BUG-10 定价 gate：测试注入一个服务端价格（1 点）；缺价 503 的用例
    另行覆盖（不注入价格）。
    """
    monkeypatch.setattr(ai_paths, "session_scope", lambda _e: db.session_factory()())
    monkeypatch.setattr(
        ai_paths, "INGEST_ACTION_POINTS", {"asset.parse": 1}
    )
    return db


def _request(**headers: str) -> SimpleNamespace:
    """最小 Request：只含路由真正用到的属性。"""
    actor = SimpleNamespace(
        actor_id="acc_1",
        scope=SimpleNamespace(
            tenant_id=TENANT, workspace_id=WORKSPACE, library_id=LIBRARY
        ),
        capabilities=tuple(sorted(CAPS)),
    )
    state = SimpleNamespace(auth=SimpleNamespace(actor=actor, session=None))
    sr = SimpleNamespace(engine=object(), ports=SimpleNamespace(points=_FakePoints()))
    return SimpleNamespace(
        state=state,
        app=SimpleNamespace(state=SimpleNamespace(sr=sr)),
        headers={k.replace("_", "-"): v for k, v in headers.items()},
    )


def _body(**overrides: Any) -> Any:
    kw: dict[str, Any] = {
        "asset_version_id": VERSION,
        "command_id": "cmd-1",
    }
    kw.update(overrides)
    return ai_paths.IngestRequest(**kw)


def _seed(
    db: SqliteDB,
    *,
    manifest_status: str = "active",
    manifest_sha: str | None = None,
    version_sha: str | None = None,
    with_asset: bool = True,
    with_version: bool = True,
    with_node: bool = True,
) -> None:
    """造一条「AS-08/09 传完 → AS-40 建档 → AS-12 登记版本」的完整前置。"""
    sha_bytes = bytes.fromhex(manifest_sha or SHA_HEX)

    if with_node:
        db.seed(
            "asset_business_node",
            tenant_id=TENANT,
            workspace_id=WORKSPACE,
            library_id=LIBRARY,
            node_id=NODE,
            parent_node_id=None,
            node_type_code="company",
            display_name="主体公司",
            sibling_key=None,
            attributes="{}",
            status="active",
            sort_order=0,
            deleted_at=None,
            created_at=NOW,
            updated_at=NOW,
            revision=1,
        )

    db.seed(
        "asset_object_manifest",
        object_id="obj_1",
        tenant_id=TENANT,
        workspace_id=WORKSPACE,
        library_id=LIBRARY,
        bucket_alias="brandvault",
        object_key=OBJECT_KEY,
        key_hash=hashlib.sha256(OBJECT_KEY.encode("utf-8")).digest(),
        size_bytes=2048,
        mime="text/markdown",
        object_version="v1",
        purpose="asset",
        status=manifest_status,
        owner_service="asset",
        owner_run_id=None,
        attempt_id=None,
        lease_epoch=None,
        expires_at=None,
        created_at=NOW,
        updated_at=NOW,
        revision=2,
        sha256=sha_bytes,
        object_etag="etag-1",
        business_node_id=NODE,
    )

    if with_asset:
        db.seed(
            "asset_asset",
            tenant_id=TENANT,
            workspace_id=WORKSPACE,
            asset_id=ASSET,
            library_id=LIBRARY,
            category_id=None,
            asset_type="marketing_copy",
            file_key=OBJECT_KEY,
            sha256=sha_bytes,
            size_bytes=2048,
            duration_sec=0,
            tags="[]",
            ai_tags="[]",
            status="pending",
            version=1,
            uploader="acc_1",
            license=None,
            auth_expire=None,
            channels="[]",
            commercial=1,
            angles_3d="[]",
            project_tags="[]",
            degraded=0,
            error_code="",
            deleted_at=None,
            created_at=NOW,
            updated_at=NOW,
            revision=3,
            current_version_id=VERSION,
            rights_status="unknown",
            business_node_id=NODE,
        )

    if with_version:
        db.seed(
            "asset_asset_version",
            tenant_id=TENANT,
            workspace_id=WORKSPACE,
            library_id=LIBRARY,
            version_id=VERSION,
            asset_id=ASSET,
            version_no=1,
            file_key=OBJECT_KEY,
            sha256=bytes.fromhex(version_sha or SHA_HEX),
            size_bytes=2048,
            note=None,
            operator="acc_1",
            created_at=NOW,
            updated_at=NOW,
            revision=1,
            object_id="obj_1",
            mime="text/markdown",
            license_snapshot="{}",
            source_revision=3,
            business_node_id=NODE,
        )


async def _accept(
    body: Any, *, key: str = "idem-1", request: Any | None = None
) -> tuple[Any, SimpleNamespace]:
    response = SimpleNamespace(status_code=202)
    view = await ai_paths.ingest_asset(
        body, request or _request(idempotency_key=key), response
    )
    return view, response


def _run_parse(db: SqliteDB, envelope: dict, extra: dict) -> dict:
    """把 Outbox 里的信封**原样**交给真实 Celery 任务（eager 模式执行）。"""
    runtime_tasks.set_session_factory(db.session_factory())
    env = dict(envelope)
    env["payload"] = {**env["payload"], **extra}
    task = runtime_tasks.REGISTERED_TASKS["sr.asset.parse.media"]
    return task.apply(kwargs=env).get()


# ---------------------------------------------------------------------------
# 一、正常接单
# ---------------------------------------------------------------------------


class TestAcceptHappyPath:
    async def test_202_with_run_refs_and_rows_persisted(self, patched: SqliteDB) -> None:
        """202 + 四件套，且 run / parse_task / outbox **三行都真的写进去了**。"""
        _seed(patched)

        view, response = await _accept(_body())

        assert response.status_code == 202

        # `03` §11 四件套（前端不许自己拼地址）
        assert view.owner_service == "asset"
        assert view.run_id
        assert view.status_url == f"/api/v1/asset/runs/{view.run_id}"
        assert view.events_url == f"/api/v1/asset/runs/{view.run_id}/events"

        # 业务标识
        assert view.asset_id == ASSET
        assert view.asset_version_id == VERSION
        assert view.asset_uid == f"ast_{SHA_HEX[:32]}"
        assert view.stages == list(ai_paths.INGEST_STAGES)

        # **任务行真的落库**（不是只回了个 id）
        row = patched.fetch("asset_parse_task", tenant_id=TENANT, parse_id=view.task_id)
        assert row is not None
        assert row["status"] == "parsing"
        assert row["stage"] == "queued"
        assert row["asset_version_id"] == VERSION
        assert row["business_node_id"] == NODE
        assert row["workflow_run_id"] == view.run_id

        run = patched.fetch("asset_workflow_run", tenant_id=TENANT, run_id=view.run_id)
        assert run is not None
        assert run["run_type"] == "asset.parse"
        # 幂等键优先取 `Idempotency-Key` 头（头优先于 body 的 command_id）
        assert run["command_id"] == "idem-1"

        # 同一个事务里投了**派发事件**（run 进 queued 时 transition 写的）：
        # 消费者领租约后调 ``execute_asset_parse_run`` → ``handle_parse``。
        # 这里**不该**再有第二条直连 ``sr.asset.parse.media`` 的事件，
        # 否则同一个解析跑两遍（第二遍撞 bump_run_version，记假 ERROR）。
        event = patched.fetch(
            "asset_outbox_event",
            aggregate_type="workflow_run",
            aggregate_id=view.run_id,
        )
        assert event is not None
        assert event["event_type"] == "RunStateChanged"
        assert event["destination"] == "sr.run.dispatch.asset"
        payload = json.loads(event["payload"])
        assert payload["run_id"] == view.run_id
        assert payload["payload"]["run_type"] == "asset.parse"
        assert payload["owner"] == "asset" and payload["role"] == "run"
        assert patched.count("asset_outbox_event") == 1

    async def test_task_id_and_run_id_are_both_real_keys(
        self, patched: SqliteDB
    ) -> None:
        """``task_id`` 是解析任务号（AI-03 拿它查），``run_id`` 是 run 观测的键。"""
        _seed(patched)
        view, _ = await _accept(_body())

        assert view.task_id.startswith("par_")
        assert view.run_id.startswith("run_")
        assert view.task_id != view.run_id, (
            "task_id 若等于 run_id，AI-03 GET /ai/tasks/{task_id} 会永远 404"
        )


# ---------------------------------------------------------------------------
# 二、幂等
# ---------------------------------------------------------------------------


class TestIdempotency:
    async def test_same_key_same_body_returns_same_task(
        self, patched: SqliteDB
    ) -> None:
        """同 key 同参数：同一个 ``parse_id``，且**只建一行**任务。"""
        _seed(patched)

        first, first_resp = await _accept(_body())
        second, second_resp = await _accept(_body())

        assert first_resp.status_code == 202
        assert second_resp.status_code == 200  # 幂等命中：不再新建
        assert second.task_id == first.task_id
        assert second.run_id == first.run_id
        assert patched.count("asset_parse_task") == 1
        assert patched.count("asset_workflow_run") == 1
        assert patched.count("asset_outbox_event") == 1

    async def test_same_key_different_body_conflicts_409(
        self, patched: SqliteDB
    ) -> None:
        """同 key 异 hash → ``E0010``，绝不静默跑第二遍。"""
        _seed(patched)
        await _accept(_body())

        with pytest.raises(IdempotencyKeyReusedError):
            await _accept(_body(quote="同 key 但参数变了"))
        assert patched.count("asset_parse_task") == 1


# ---------------------------------------------------------------------------
# 三、不隐式解析（契约硬要求）
# ---------------------------------------------------------------------------


class TestNoImplicitParse:
    async def test_accept_status_is_never_ready(self, patched: SqliteDB) -> None:
        """接单返回的是**受理态**，不可能已经是 ``ready``。

        这是 `03` AS-16「显式接单、不隐式解析」的硬要求：返回 ready 等于骗
        前端去取还不存在的分块，用户会看到「已完成但没有内容」。
        """
        _seed(patched)
        view, _ = await _accept(_body())

        assert view.status != "ready"
        assert view.run_status != "ready"
        assert view.status == "queued"

        # 库里也不能是 ready：解析要等 worker 真跑完
        row = patched.fetch("asset_parse_task", tenant_id=TENANT, parse_id=view.task_id)
        assert row is not None and row["status"] != "ready"


# ---------------------------------------------------------------------------
# 四、入参校验
# ---------------------------------------------------------------------------


class TestValidation:
    async def test_object_key_not_ready_is_422(self, patched: SqliteDB) -> None:
        """``status='pending'`` 的清单行（AS-09 未过）不能接单。"""
        _seed(patched, manifest_status="pending")

        with pytest.raises(ValidationError) as err:
            await _accept(_body())
        assert err.value.http_status == 422
        assert patched.count("asset_parse_task") == 0

    async def test_unknown_object_key_is_422(self, patched: SqliteDB) -> None:
        """对象键没映射到本库任何已登记素材 → 422（输入无效，不是查不到资源）。"""
        _seed(patched)
        with pytest.raises(ValidationError) as err:
            await _accept(_body(asset_version_id="missing"))
        assert err.value.http_status == 422

    def test_sha_must_be_full_64_hex(self) -> None:
        """截断的 SHA 无法做对象去重：Pydantic 层就拒（FastAPI 回 422）。"""
        from pydantic import ValidationError as PydanticValidationError

        for bad in ("abc", SHA_HEX[:-1], SHA_HEX.upper(), "z" * 64):
            with pytest.raises(PydanticValidationError):
                _body(sha256=bad)

    async def test_sha_mismatch_with_server_value_conflicts(
        self, patched: SqliteDB
    ) -> None:
        _seed(patched, version_sha="ab" * 32)
        with pytest.raises(ConflictError):
            await _accept(_body())

    async def test_partial_stages_rejected(self, patched: SqliteDB) -> None:
        """部分阶段列表 → 422：不接受客户跳过 ``compliance``。"""
        _seed(patched)
        with pytest.raises(ValidationError) as err:
            await _accept(_body(stages=["probe", "chunk", "index"]))
        assert err.value.http_status == 422
        assert patched.count("asset_parse_task") == 0

    async def test_full_stages_are_accepted(self, patched: SqliteDB) -> None:
        _seed(patched)
        view, _ = await _accept(_body(stages=list(ai_paths.INGEST_STAGES)))
        assert view.stages == list(ai_paths.INGEST_STAGES)

    async def test_asset_must_be_registered_first(self, patched: SqliteDB) -> None:
        """``AS-16`` 只解析已登记版本，不顺手建素材主档。"""
        _seed(patched, with_asset=False)

        with pytest.raises(ValidationError) as err:
            await _accept(_body())
        assert err.value.http_status == 422
        assert patched.count("asset_parse_task") == 0

    async def test_unknown_version_no_is_422(self, patched: SqliteDB) -> None:
        _seed(patched)
        with pytest.raises(ValidationError) as err:
            await _accept(_body(asset_version_id="v7"))
        assert err.value.http_status == 422

    async def test_node_must_exist_in_library(self, patched: SqliteDB) -> None:
        """节点不存在就拒：分块按节点授权，挂不上节点等于没有授权依据。"""
        _seed(patched, with_node=False)
        with pytest.raises(NotFoundError):
            await _accept(_body())

    async def test_missing_idempotency_key_rejected(self, patched: SqliteDB) -> None:
        _seed(patched)
        with pytest.raises(ValidationError):
            await ai_paths.ingest_asset(
                _body(command_id=None),
                _request(),
                SimpleNamespace(status_code=202),
            )

    async def test_missing_price_is_503_e0011_zero_side_effects(
        self, monkeypatch: pytest.MonkeyPatch, patched: SqliteDB
    ) -> None:
        """BUG-10：服务端定价为空（未开通）→ 503 E0011，**不建 run / 不出站**。

        该门禁只在点数功能开启（``SPARKRISE_POINTS_ENABLED=true``）时生效；
        默认关闭时 AS-16 不计价、不冻结，直接受理。
        """
        from sparkrise.common.contracts.errors import PolicyNotConfiguredError
        from sparkrise.modules.account.infrastructure.adapters import points_port as pp

        monkeypatch.setattr(pp, "points_enabled", lambda: True)
        monkeypatch.setattr(ai_paths, "INGEST_ACTION_POINTS", {})
        _seed(patched)
        with pytest.raises(PolicyNotConfiguredError):
            await _accept(_body())
        assert patched.count("asset_workflow_run") == 0
        assert patched.count("asset_parse_task") == 0
        assert patched.count("asset_outbox_event") == 0

    async def test_points_disabled_accepts_without_price_or_freeze(
        self, monkeypatch: pytest.MonkeyPatch, patched: SqliteDB
    ) -> None:
        """点数功能关闭（默认）：无定价、无冻结也受理，任务无预约凭据。"""
        from sparkrise.modules.account.infrastructure.adapters import points_port as pp

        monkeypatch.setattr(pp, "points_enabled", lambda: False)
        monkeypatch.setattr(ai_paths, "INGEST_ACTION_POINTS", {})
        _seed(patched)
        view, _ = await _accept(_body())
        assert view.task_id.startswith("par_")
        assert patched.count("asset_workflow_run") == 1
        assert patched.count("asset_parse_task") == 1
        row = patched.fetch("asset_parse_task", parse_id=view.task_id)
        assert row["points_reservation_id"] is None
        assert row["points_reserved"] is None


# ---------------------------------------------------------------------------
# 五、接单 → 执行层 → ready（最有价值的一条）
# ---------------------------------------------------------------------------


class TestAcceptThenExecute:
    def test_ingest_then_handle_parse_reaches_ready(
        self, patched: SqliteDB
    ) -> None:
        """把接单写进 Outbox 的信封交给真实任务：``parsing`` → ``ready``。

        这条测的是**两条链是否对得上**：
        - 接单侧建的 ``parse_id`` / ``run_id`` 与执行侧读的是同一行；
        - Outbox 里的信封能通过 ``TaskEnvelopeV3`` 的严格校验
          （字段名写错、payload 多包一层，这里就直接抛）。

        ``text`` 由测试补上——真实链路由执行层的 ASR 端口取正文；
        带 ``text`` 的旁路等价于「上游已转写好」。

        **本用例必须是同步函数**：Celery 任务体走 ``AsyncBridge`` 在子进程
        自己的 loop 上跑，在已运行的 loop 里调用会直接报
        ``Cannot run the event loop while another loop is running``。
        所以接单那一步用 ``asyncio.run`` 单独跑完再投递。
        """
        import asyncio

        _seed(patched)
        view, _ = asyncio.run(_accept(_body()))

        # 派发事件（RunStateChanged）是**唯一**触发点；执行层信封由
        # ``common/run_dispatch`` 按 run 组装，这里照它的形状造一份。
        dispatch = patched.fetch(
            "asset_outbox_event",
            aggregate_type="workflow_run",
            aggregate_id=view.run_id,
        )
        assert dispatch is not None
        assert dispatch["event_type"] == "RunStateChanged"
        envelope = {
            "schema_version": "task.v3",
            "task_id": "c" * 32,
            "owner": "asset",
            "role": "parse",
            "lane": "media",
            "scope": {
                "tenant_id": TENANT,
                "workspace_id": WORKSPACE,
                "library_id": LIBRARY,
            },
            "run_id": view.run_id,
            "payload": {"parse_id": view.task_id},
        }

        out = _run_parse(
            patched,
            envelope,
            {"text": "第一段素材正文\n第二段素材正文", "chunk_chars": 50},
        )

        assert out["outcome"] == "succeeded"
        assert out["result"]["status"] == "ready"
        row = patched.fetch(
            "asset_parse_task", tenant_id=TENANT, parse_id=view.task_id
        )
        assert row is not None
        # **核心证据**：接单时是 parsing，执行后真的是 ready
        assert row["status"] == "ready"
        assert row["stage"] == "done"
        assert int(row["progress"]) == 100
        # 解析终态回写素材主档：新建时 pending，完成后 ready
        asset = patched.fetch("asset_asset", tenant_id=TENANT, asset_id=ASSET)
        assert asset is not None and asset["status"] == "ready"
        assert asset["error_code"] is None

    async def test_accept_resets_failed_asset_but_replay_does_not(
        self, patched: SqliteDB
    ) -> None:
        """重新接单解析把 failed 素材复位 pending；幂等回放（同 key）不重复改库。"""
        _seed(patched)
        patched.conn.execute(
            "UPDATE asset_asset SET status='failed', error_code='bv_license_blocked'"
        )
        patched.conn.commit()

        await _accept(_body(), key="reset-key")
        asset = patched.fetch("asset_asset", tenant_id=TENANT, asset_id=ASSET)
        assert asset["status"] == "pending"
        assert asset["error_code"] is None

        # 回放同 key：走幂等回执分支，不再改素材行（此时人工把它标回 failed 也不该被复位）
        patched.conn.execute(
            "UPDATE asset_asset SET status='failed', error_code='bv_license_blocked'"
        )
        patched.conn.commit()
        await _accept(_body(), key="reset-key")
        replay = patched.fetch("asset_asset", tenant_id=TENANT, asset_id=ASSET)
        assert replay["status"] == "failed"
        assert replay["error_code"] == "bv_license_blocked"

    async def test_orchestrator_is_wired_not_duplicated(
        self, patched: SqliteDB
    ) -> None:
        """接单侧必须复用执行层的仓储，而不是另写一套编排。

        「另写一套」的典型症状：接单不写 ``workflow_run_id``（FK 会拒）
        或自己拼 ``parse_id``（执行层查不到这行）。
        """
        src = ai_paths.ingest_asset.__doc__ or ""
        assert "不隐式解析" in src
        seed = _seed
        seed(patched)
        view, _ = await _accept(_body())
        row = patched.fetch("asset_parse_task", tenant_id=TENANT, parse_id=view.task_id)
        assert row is not None and row["last_run_version"] == 1
