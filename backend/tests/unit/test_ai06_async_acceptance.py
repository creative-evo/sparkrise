"""AI-06 真异步 202 受理的 DTO / 端点单测（31 §13.6 / 47 CHG-004）。

测试重点不是「引擎判得对不对」（那是 ``test_ai06_compliance.py`` 的事），
而是受理口有没有把**真实 run** 建出来、有没有把输入冻结成可重放的快照、
以及重试是否会重复建 run。文本目标也走异步，不再同步跑引擎。
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import pytest
from pydantic import ValidationError as PydanticValidationError

from sparkrise.common.contracts.errors import (
    ConflictError,
    IdempotencyKeyReusedError,
    ReasonCode,
    ValidationError,
)
from sparkrise.modules.asset.api.routes import ai_paths
from tests.unit._sqlite_session import SqliteDB

TENANT = "t1"
WORKSPACE = "w1"
LIBRARY = "lib1"
NODE = "nod1"
ASSET_UID = "ast_" + "a" * 32
VERSION = "ver_1"
NOW = datetime(2026, 12, 13, 9, 0, tzinfo=UTC)

TABLES = (
    "asset_business_node",
    "asset_asset",
    "asset_asset_version",
    "asset_workflow_run",
    "asset_workflow_step",
    "asset_outbox_event",
    "asset_idempotency_record",
)

CAPS = frozenset({"asset_manage"})


class _FakePoints:
    """点数端口替身：本文件只关心「受理时冻结被调到了」，账务真值在别处测。"""

    async def reserve_points(self, **kwargs: Any) -> SimpleNamespace:
        return SimpleNamespace(reservation_id="prsv_test")

    async def release_points(self, **kwargs: Any) -> None:
        return None


@pytest.fixture()
def db() -> Any:
    d = SqliteDB(TABLES)
    try:
        yield d
    finally:
        d.close()


def _seed_node(db: SqliteDB) -> None:
    """本库根节点：文本 target 的当前业务节点权威来源。"""
    db.seed(
        "asset_business_node",
        tenant_id=TENANT,
        workspace_id=WORKSPACE,
        library_id=LIBRARY,
        node_id=NODE,
        parent_node_id=None,
        node_type_code="library_root",
        display_name="素材库根",
        sibling_key=None,
        attributes="{}",
        status="active",
        sort_order=0,
        deleted_at=None,
        created_at=NOW,
        updated_at=NOW,
        revision=1,
    )


@pytest.fixture()
def patched(monkeypatch: pytest.MonkeyPatch, db: SqliteDB) -> SqliteDB:
    monkeypatch.setattr(ai_paths, "session_scope", lambda _e: db.session_factory()())
    # 卡5 起「有价才受理」：受理前置条件包含服务端定价，本文件给一个价，
    # 缺价 → 503 E0011 的行为单独在 test_ai06_billing_boundary.py 里测。
    monkeypatch.setitem(
        ai_paths.SERVER_ACTION_POINTS, ai_paths.COMPLIANCE_PRICING_ACTION, 3
    )
    _seed_node(db)
    return db


def _request(key: str = "idem-1") -> SimpleNamespace:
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
        headers={"idempotency-key": key},
    )


def _body(target: Any = None, **overrides: Any) -> ai_paths.ComplianceCheckRequest:
    payload: dict[str, Any] = {
        "target": target or {"kind": "text", "text": "一篇正常文案"},
        "command_id": "cmd-1",
    }
    payload.update(overrides)
    return ai_paths.ComplianceCheckRequest(**payload)


async def _accept(
    body: ai_paths.ComplianceCheckRequest,
    *,
    request: SimpleNamespace | None = None,
) -> tuple[ai_paths.ComplianceAccepted, SimpleNamespace]:
    response = SimpleNamespace(status_code=202)
    view = await ai_paths.create_compliance_check(
        body, request or _request(), response
    )
    return view, response


def _seed_evidence(db: SqliteDB) -> None:
    """造一条 ready 素材 + 指定版本（本域可读的已解析证据）。"""
    sha = b"\x01" * 32
    db.seed(
        "asset_asset",
        tenant_id=TENANT,
        workspace_id=WORKSPACE,
        asset_id=ASSET_UID,
        library_id=LIBRARY,
        category_id=None,
        asset_type="video",
        file_key="asset/t1/video.mp4",
        sha256=sha,
        size_bytes=4096,
        duration_sec=30,
        tags="[]",
        ai_tags="[]",
        status="ready",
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
        revision=1,
        current_version_id=VERSION,
        rights_status="unknown",
        business_node_id=NODE,
    )
    db.seed(
        "asset_asset_version",
        tenant_id=TENANT,
        workspace_id=WORKSPACE,
        library_id=LIBRARY,
        version_id=VERSION,
        asset_id=ASSET_UID,
        version_no=1,
        file_key="asset/t1/video.mp4",
        sha256=sha,
        size_bytes=4096,
        note=None,
        operator="acc_1",
        created_at=NOW,
        updated_at=NOW,
        revision=1,
        object_id="obj_1",
        mime="video/mp4",
        license_snapshot="{}",
        source_revision=1,
        business_node_id=NODE,
    )

def _route() -> Any:
    return next(
        r
        for r in ai_paths.router.routes
        if r.path == "/api/v1/ai/compliance/check" and "POST" in r.methods
    )


class TestTargetDiscriminatedUnion:
    """T-IF09：asset/text/timeline 严格三选一。"""

    @pytest.mark.parametrize(
        ("target", "cls"),
        [
            (
                {"kind": "asset", "asset_uid": ASSET_UID, "asset_version_id": "v1"},
                ai_paths.AssetComplianceTarget,
            ),
            ({"kind": "text", "text": "文案"}, ai_paths.TextComplianceTarget),
            (
                {"kind": "timeline", "edit_version_ref": "edit_1"},
                ai_paths.TimelineComplianceTarget,
            ),
        ],
    )
    def test_each_kind_validates(self, target: dict, cls: type) -> None:
        assert isinstance(_body(target).target, cls)

    def test_missing_kind_rejected(self) -> None:
        with pytest.raises(PydanticValidationError):
            _body({"text": "文案"})

    def test_extra_field_inside_target_rejected(self) -> None:
        with pytest.raises(PydanticValidationError):
            _body({"kind": "text", "text": "文案", "asset_uid": ASSET_UID})

    def test_extra_field_on_request_rejected(self) -> None:
        with pytest.raises(PydanticValidationError):
            _body(text="顶层多传的字段")

    def test_asset_uid_and_ref_bounds(self) -> None:
        for bad in (
            {"kind": "asset", "asset_uid": "ast_xyz", "asset_version_id": "v1"},
            {"kind": "asset", "asset_uid": ASSET_UID, "asset_version_id": "x" * 151},
            {"kind": "timeline", "edit_version_ref": "x" * 151},
        ):
            with pytest.raises(PydanticValidationError):
                _body(bad)

    def test_text_boundaries(self) -> None:
        assert _body({"kind": "text", "text": "字" * 8000}).target.text == "字" * 8000
        assert _body({"kind": "text", "text": "😀" * 8000}).target.text == "😀" * 8000
        with pytest.raises(PydanticValidationError):
            _body({"kind": "text", "text": "字" * 8001})
        with pytest.raises(PydanticValidationError):
            _body({"kind": "text", "text": ""})

    def test_text_32kib_validator(self) -> None:
        # 8000 字符上限已经严于 32KiB，直接调字节校验器守住独立边界。
        assert ai_paths.TextComplianceTarget._utf8_limit("😀" * 8000)
        assert ai_paths.TextComplianceTarget._utf8_limit("😀" * 8192)
        with pytest.raises(ValueError, match="32KiB"):
            ai_paths.TextComplianceTarget._utf8_limit("😀" * 8193)


class TestAsyncAcceptance:
    """T-IF10：202 回执形状 + 真实 run/step/outbox 落库。"""

    def test_route_is_202_with_contract_response_model(self) -> None:
        route = _route()
        assert route.status_code == 202
        assert route.response_model is ai_paths.ComplianceAccepted

    async def test_text_target_returns_full_receipt(self, patched: SqliteDB) -> None:
        view, response = await _accept(_body())

        assert response.status_code == 202
        assert set(view.model_dump()) == {
            "owner_service",
            "run_id",
            "task_id",
            "status",
            "run_status",
            "status_url",
            "events_url",
            "result_url",
        }
        assert view.owner_service == "asset"
        assert view.status == "queued"
        assert view.run_status == "queued"
        assert view.task_id == view.run_id
        assert view.result_url == f"/api/v1/ai/tasks/{view.task_id}"
        links = {
            "owner_service": view.owner_service,
            "status_url": view.status_url,
            "events_url": view.events_url,
        }
        assert links == ai_paths.run_links("asset", view.run_id)

    async def test_run_step_and_single_dispatch_event(self, patched: SqliteDB) -> None:
        view, _ = await _accept(_body(brand_id="brand_1", channels=["wechat"]))

        run = patched.fetch(
            "asset_workflow_run", tenant_id=TENANT, run_id=view.run_id
        )
        assert run is not None
        assert run["run_type"] == "asset.compliance"
        assert run["aggregate_type"] == "workflow_run"
        # start() 不支持 aggregate_id 自引用：run 行用幂等键作稳定根。
        assert run["aggregate_id"] == "idem-1"
        assert run["command_id"] == "idem-1"
        assert run["status"] == "queued"
        assert run["business_node_id"] == NODE

        step = patched.fetch(
            "asset_workflow_step", tenant_id=TENANT, run_id=view.run_id
        )
        assert step is not None
        assert step["step_key"] == "compliance_input"
        assert step["step_version"] == "1"
        assert step["status"] == "pending"
        assert step["business_node_id"] == NODE
        snapshot = json.loads(step["input_snapshot"])
        assert snapshot["kind"] == "text"
        assert snapshot["text"] == "一篇正常文案"
        assert snapshot["brand_id"] == "brand_1"
        assert snapshot["channels"] == ["wechat"]
        assert snapshot["purpose"] == "publish"
        assert snapshot["quote"] is None
        assert snapshot["usage_at"] is None
        assert snapshot["run_id"] == view.run_id
        assert snapshot["revision"] == 1
        assert snapshot["input_hash"]
        assert snapshot["source_ref"].startswith(f"compliance_input:{view.run_id}:1:")

        # transition(queued) 写的唯一一条 RunStateChanged；再投一条会跑两遍。
        assert patched.count("asset_outbox_event") == 1
        event = patched.fetch(
            "asset_outbox_event",
            tenant_id=TENANT,
            aggregate_type="workflow_run",
            aggregate_id=view.run_id,
        )
        assert event is not None and event["event_type"] == "RunStateChanged"
        payload = json.loads(event["payload"])
        assert payload["payload"]["run_type"] == "asset.compliance"
        # 事件自身的聚合根仍是 run_id（派发按 run 自根），嵌套 payload 跟 run 行。
        assert payload["payload"]["aggregate_id"] == "idem-1"

    async def test_asset_target_with_evidence_is_accepted(
        self, patched: SqliteDB
    ) -> None:
        _seed_evidence(patched)
        target = {
            "kind": "asset",
            "asset_uid": ASSET_UID,
            "asset_version_id": VERSION,
        }
        view, response = await _accept(_body(target))

        assert response.status_code == 202
        run = patched.fetch(
            "asset_workflow_run", tenant_id=TENANT, run_id=view.run_id
        )
        assert run is not None and run["run_type"] == "asset.compliance"
        assert run["business_node_id"] == NODE
        step = patched.fetch(
            "asset_workflow_step", tenant_id=TENANT, run_id=view.run_id
        )
        assert step["business_node_id"] == NODE
        snapshot = json.loads(step["input_snapshot"])
        assert snapshot["asset_uid"] == ASSET_UID
        assert snapshot["asset_version_id"] == VERSION
        assert "text" not in snapshot


class TestEvidencePrecheck:
    """T-IF13：缺 probe / 转写 / 帧证据 409，不自动补跑。"""

    async def test_asset_without_evidence_is_409(self, patched: SqliteDB) -> None:
        target = {
            "kind": "asset",
            "asset_uid": ASSET_UID,
            "asset_version_id": VERSION,
        }
        with pytest.raises(ConflictError) as err:
            await _accept(_body(target))
        assert err.value.http_status == 409
        # INPUT_NOT_READY 未注册：用最接近的已注册值，不自造枚举。
        assert err.value.data.reason == ReasonCode.VALIDATION_FAILED
        assert patched.count("asset_workflow_run") == 0
        assert patched.count("asset_workflow_step") == 0

    async def test_text_without_current_node_fails_explicitly(
        self, patched: SqliteDB
    ) -> None:
        patched.conn.execute(
            'DELETE FROM "asset_business_node" WHERE "node_id" = ?', (NODE,)
        )
        with pytest.raises(ValidationError) as err:
            await _accept(_body())
        assert "库根节点" in err.value.message
        assert patched.count("asset_workflow_run") == 0

    async def test_asset_not_ready_is_409(self, patched: SqliteDB) -> None:
        _seed_evidence(patched)
        patched.conn.execute(
            'UPDATE "asset_asset" SET "status" = ? WHERE "asset_id" = ?',
            ("pending", ASSET_UID),
        )
        target = {
            "kind": "asset",
            "asset_uid": ASSET_UID,
            "asset_version_id": VERSION,
        }
        with pytest.raises(ConflictError) as err:
            await _accept(_body(target))
        assert err.value.http_status == 409
        assert patched.count("asset_workflow_run") == 0

    async def test_timeline_is_409_without_readable_evidence(
        self, patched: SqliteDB
    ) -> None:
        with pytest.raises(ConflictError) as err:
            await _accept(_body({"kind": "timeline", "edit_version_ref": "edit_1"}))
        assert err.value.http_status == 409
        assert patched.count("asset_workflow_run") == 0


class TestIdempotency:
    async def test_same_key_replays_original_receipt_as_200(
        self, patched: SqliteDB
    ) -> None:
        first, first_resp = await _accept(_body())
        second, second_resp = await _accept(_body())

        assert first_resp.status_code == 202
        assert second_resp.status_code == 200
        assert second.model_dump() == first.model_dump()
        assert patched.count("asset_workflow_run") == 1
        assert patched.count("asset_workflow_step") == 1
        assert patched.count("asset_outbox_event") == 1
        assert patched.count("asset_idempotency_record") == 1

    async def test_same_key_different_body_conflicts(self, patched: SqliteDB) -> None:
        await _accept(_body())
        with pytest.raises(IdempotencyKeyReusedError):
            await _accept(_body(quote="换了一份报价"))
        assert patched.count("asset_workflow_run") == 1
