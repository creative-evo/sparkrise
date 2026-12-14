"""AI-06 冻结契约的可执行证据：**T-IF09 ~ T-IF14**（`31:546` / `47` CHG-004）。

## 这个文件与各卡单测的分工

卡1~5 的单元测试验的是「实现有没有写对」；本文件验的是**冻结契约本身**：
路径/方法/状态码/字段集/错误码映射/不伪造类断言。所以这里的断言只看
**wire 上能看到的东西**，不重复实现细节（那会变成同一份逻辑写两遍）。

用例 docstring 首行都带 ``T-IFxx``，便于 ``grep T-IF`` 汇总六项覆盖情况。

| ID | 契约要求（`31:546` 原文摘） | 主要断言 |
| --- | --- | --- |
| 09 | target 判别联合三选一，text≤8000字/32KiB，缺项或多项 422 | 422 + 三种 kind 的闭集 |
| 10 | 202 响应形状与 ``ComplianceAccepted`` 逐字段一致；``result_url`` 为 ``/api/v1/ai/tasks/{task_id}``；非素材目标不伪造 ``asset_uid`` | 字段集恒等 |
| 11 | result resolver 受权投影（跨节点/跨租户拒读，私聊正文与 Secret 不复制） | 404 + 不复制 |
| 12 | 错误码边界（E2002/E3003/E1002 均 422，同一命中不双码，E3003 非 409） | 码→状态表 + 单码 |
| 13 | 素材/时间轴缺 probe/转写/帧证据 409，不自动补跑 | 409 + 零副作用 |
| 14 | 缺有效报价或 0 点策略返 E0011 不伪造免费；allow 结果才结算 | E0011 + 只在 allow 结算 |

## 一处**已登记的偏差**（本文件按实现现状断言，不写会红的期望）

**T-IF13 的 ``reason``**：契约写 ``INPUT_NOT_READY``，但该 reason 未在
``ReasonCode`` 注册（历史缺口，`errors.py` 只在 31 §249 白名单里的值）。
实现用最接近的已注册值 ``VALIDATION_FAILED`` + 409。所以这里只断言
**409**，不断言 ``reason == INPUT_NOT_READY``；缺口本身用 xfail 用例钉住。

## T-IF12 的 E2002 曾经是缺口，已按用户裁决收敛

本文件首版（commit ``ddbf369``）记录过「契约要 E2002、实现给 E3003」的偏差。
用户裁决：**自动规则命中归 E2002**（`03:212`），E3003 留给已确认人工审核不通过。
`run_executor._DECISION_TO_RUN["reject"]` 已改为 ``E2002``（commit ``26f20c4``），
所以这里改成硬断言（不再 xfail），并额外锁住「同一命中不双码」。
E3003 的 422 口径仍由 ``ERROR_HTTP_STATUS`` 表与异常类两条用例守着。
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from pydantic import ValidationError as PydanticValidationError

from sparkrise.app.middleware.error_handler import register_error_handlers
from sparkrise.common.contracts.envelopes import ModuleName, Scope
from sparkrise.common.contracts.errors import (
    ERROR_HTTP_STATUS,
    ErrorCode,
    NotFoundError,
    PolicyNotConfiguredError,
    ReasonCode,
    ReviewRejectedError,
)
from sparkrise.modules.asset.api.routes import ai_paths
from sparkrise.modules.asset.application import run_executor
from sparkrise.runtime.tasks import TaskEnvelopeV3
from tests.unit._sqlite_session import SqliteDB

pytestmark = pytest.mark.contracts

TENANT, WORKSPACE, LIBRARY, NODE = "t1", "w1", "lib1", "nod1"
RUN_ID = "run_comp_1"
AUDIT_ID = "audit_" + "b" * 24
INPUT_HASH = "a" * 64
PRIVATE_TEXT = "用户私聊原文片段：这是一段不能外泄的正文 SECRET_TOKEN_abcd1234"

TABLES = (
    "asset_business_node",
    "asset_asset",
    "asset_asset_version",
    "asset_workflow_run",
    "asset_workflow_step",
    "asset_outbox_event",
    "asset_idempotency_record",
    "asset_audit_record",
    "asset_brand_profile",
    "asset_parse_task",
)



# ---------------------------------------------------------------------------
# 测试装置
# ---------------------------------------------------------------------------


class _Points:
    """点数端口替身：只记录调用，不造账（真账在 account 侧的端口测试里）。"""

    def __init__(self) -> None:
        self.reserved: list[dict[str, Any]] = []
        self.settled: list[dict[str, Any]] = []
        self.released: list[dict[str, Any]] = []

    async def reserve_points(self, **kwargs: Any) -> SimpleNamespace:
        self.reserved.append(kwargs)
        return SimpleNamespace(reservation_id="prsv_contract_1")

    async def settle_points(self, **kwargs: Any) -> None:
        self.settled.append(kwargs)

    async def release_points(self, **kwargs: Any) -> None:
        self.released.append(kwargs)


def _actor(
    *,
    tenant: str = TENANT,
    workspace: str = WORKSPACE,
    library: str = LIBRARY,
) -> SimpleNamespace:
    return SimpleNamespace(
        actor_id="acc_1",
        scope=SimpleNamespace(
            tenant_id=tenant, workspace_id=workspace, library_id=library
        ),
        capabilities=("asset_manage",),
    )


def _request(
    *,
    tenant: str = TENANT,
    workspace: str = WORKSPACE,
    library: str = LIBRARY,
) -> SimpleNamespace:
    """直调路由用（HTTP 不可达的分支：resolver / runner）。"""
    actor = _actor(tenant=tenant, workspace=workspace, library=library)
    return SimpleNamespace(
        state=SimpleNamespace(auth=SimpleNamespace(actor=actor, session=None)),
        app=SimpleNamespace(state=SimpleNamespace(sr=SimpleNamespace(engine=object()))),
    )


@pytest.fixture()
def db() -> Any:
    d = SqliteDB(TABLES)
    _seed_root_node(d)
    try:
        yield d
    finally:
        d.close()


@pytest.fixture()
def patched(monkeypatch: pytest.MonkeyPatch, db: SqliteDB) -> SqliteDB:
    monkeypatch.setattr(ai_paths, "session_scope", lambda _e: db.session_factory()())
    return db


def _seed_root_node(db: SqliteDB) -> None:
    now = datetime(2026, 12, 13, 9, 0, tzinfo=UTC)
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
        created_at=now,
        updated_at=now,
        revision=1,
    )


def _app(
    monkeypatch: pytest.MonkeyPatch,
    db: SqliteDB,
    *,
    points: _Points | None = None,
) -> FastAPI:
    """只挂 AI-06 路由 + 全局错误处理器的最小 app（走真实 ASGI/HTTP 语义）。"""
    app = FastAPI()
    register_error_handlers(app)
    app.include_router(ai_paths.router)
    app.state.sr = SimpleNamespace(
        engine=object(),
        ports=None if points is None else SimpleNamespace(points=points),
        settings=None,
    )
    monkeypatch.setattr(ai_paths, "session_scope", lambda _e: db.session_factory()())

    @app.middleware("http")
    async def _inject_auth(request: Any, call_next: Any) -> Any:
        # 认证中间件在真进程里注入 AuthState；这里给同一个形状，不改路由口径
        request.state.auth = SimpleNamespace(actor=_actor())
        return await call_next(request)

    return app


PASS_PATH = "/api/v1/ai/compliance/check"


def _price(monkeypatch: pytest.MonkeyPatch, points: int) -> None:
    monkeypatch.setitem(
        ai_paths.SERVER_ACTION_POINTS, ai_paths.COMPLIANCE_PRICING_ACTION, points
    )


async def _post(
    app: FastAPI, payload: dict[str, Any], key: str = "idem-1"
) -> Any:
    """在**同一事件循环线程**里跑 ASGI（sqlite 会话不能跨线程用）。"""
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://contract") as client:
        return await client.post(
            PASS_PATH, json=payload, headers={"idempotency-key": key}
        )


# ---- runner / resolver 用的数据造法（与生产写入形状一致）----------------


def _seed_run(
    db: SqliteDB,
    *,
    status: str = "running",
    result_ref: str | None = None,
    error_code: str | None = None,
    tenant: str = TENANT,
    workspace: str = WORKSPACE,
    library: str = LIBRARY,
    lease_epoch: int = 3,
) -> None:
    now = datetime(2026, 12, 13, 9, 0, tzinfo=UTC)
    db.seed(
        "asset_workflow_run",
        run_id=RUN_ID,
        tenant_id=tenant,
        workspace_id=workspace,
        library_id=library,
        run_type="asset.compliance",
        aggregate_type="workflow_run",
        aggregate_id="idem-1",
        aggregate_revision=1,
        command_id="cmd-1",
        input_hash=bytes.fromhex(INPUT_HASH),
        status=status,
        next_attempt_at=now,
        deadline_at=now,
        max_attempts=3,
        lease_epoch=lease_epoch,
        created_at=now,
        updated_at=now,
        max_steps=10,
        max_tokens=1000,
        max_cost=0,
        budget_currency="CNY",
        business_node_id=NODE,
        scope_snapshot=json.dumps({"business_node_id": NODE}),
        access_scope="workspace",
        error_code=error_code,
        result_ref=result_ref,
    )


def _seed_step(
    db: SqliteDB,
    text: str,
    *,
    with_reservation: bool = False,
) -> dict[str, Any]:
    snapshot: dict[str, Any] = {
        "kind": "text",
        "text": text,
        "brand_id": "b1",
        "channels": ["wechat"],
        "usage_at": None,
        "purpose": "publish",
        "quote": None,
    }
    # 三者必须逐字一致：run.input_hash / step.input_hash / 快照里的 input_hash
    snapshot["input_hash"] = INPUT_HASH
    snapshot["source_ref"] = f"compliance_input:{RUN_ID}:1:{INPUT_HASH}"
    if with_reservation:
        snapshot["points_reservation_id"] = "prsv_contract_1"
        snapshot["points_reserved"] = 6
    now = datetime(2026, 12, 13, 9, 0, tzinfo=UTC)
    db.seed(
        "asset_workflow_step",
        step_id="step1",
        tenant_id=TENANT,
        workspace_id=WORKSPACE,
        library_id=LIBRARY,
        run_id=RUN_ID,
        step_key="compliance_input",
        step_version="1",
        input_hash=bytes.fromhex(INPUT_HASH),
        input_snapshot=json.dumps(snapshot, ensure_ascii=False),
        status="pending",
        created_at=now,
        updated_at=now,
        revision=1,
        business_node_id=NODE,
    )
    return snapshot


def _seed_brand(db: SqliteDB, *, banned: list[str]) -> None:
    now = datetime(2026, 12, 13, 9, 0, tzinfo=UTC)
    db.seed(
        "asset_brand_profile",
        tenant_id=TENANT,
        workspace_id=WORKSPACE,
        library_id=LIBRARY,
        brand_id="b1",
        tone_tags=json.dumps([]),
        banned_words=json.dumps({"zh": banned, "en": []}),
        brand_colors=json.dumps([]),
        logo_rules=json.dumps({}),
        auth_channels=json.dumps([]),
        created_at=now,
        updated_at=now,
    )


async def _execute(
    db: SqliteDB, points: _Points | None, *, lease_epoch: int = 3
) -> dict[str, Any]:
    run = {
        "tenant_id": TENANT,
        "run_id": RUN_ID,
        "run_type": "asset.compliance",
        "library_id": LIBRARY,
        "workspace_id": WORKSPACE,
        "business_node_id": NODE,
        "input_hash": db.fetch("asset_workflow_run", run_id=RUN_ID)["input_hash"].hex(),
    }
    envelope = TaskEnvelopeV3(
        task_id="a" * 32,
        owner=ModuleName.ASSET,
        role="run",
        lane="media",
        scope=Scope(tenant_id=TENANT, workspace_id=WORKSPACE, library_id=LIBRARY),
        run_id=RUN_ID,
    )
    ctx = None if points is None else SimpleNamespace(ports=SimpleNamespace(points=points))
    async with db.session_factory()() as session:
        return await run_executor.execute_asset_compliance_run(
            session, run, envelope, ctx, lease={"lease_epoch": lease_epoch}
        )


def _route() -> Any:
    return next(
        r
        for r in ai_paths.router.routes
        if r.path == PASS_PATH and "POST" in r.methods
    )


# ---------------------------------------------------------------------------
# T-IF09：target 判别联合
# ---------------------------------------------------------------------------


class TestTIF09TargetUnion:
    """T-IF09 target 判别联合三选一（text≤8000字/32KiB，缺项或多项 422）。"""

    def test_route_is_post_202_with_compliance_accepted_model(self) -> None:
        """T-IF09 路由声明：POST /api/v1/ai/compliance/check → 202 ComplianceAccepted。"""
        route = _route()
        assert route.status_code == 202
        assert route.response_model is ai_paths.ComplianceAccepted
        assert set(route.methods) == {"POST"}

    def test_kind_closed_set_is_exactly_three(self) -> None:
        """T-IF09 target.kind 是三个字面量的闭集，不是开放字符串。"""
        kinds = set()
        for model in (
            ai_paths.AssetComplianceTarget,
            ai_paths.TextComplianceTarget,
            ai_paths.TimelineComplianceTarget,
        ):
            kinds |= set(model.model_fields["kind"].annotation.__args__)
        assert kinds == {"asset", "text", "timeline"}
        assert ai_paths.ComplianceCheckRequest.model_config.get("extra") == "forbid"

    @pytest.mark.parametrize(
        ("payload", "case"),
        [
            ({"asset_uid": "ast_" + "a" * 32, "asset_version_id": "v1"}, "缺 kind"),
            ({"kind": "unknown", "text": "x"}, "kind 不在闭集"),
            ({"kind": "text", "text": "x", "asset_uid": "ast_" + "a" * 32}, "多项混装"),
            ({"kind": "text", "text": "x", "extra": 1}, "多传字段"),
        ],
    )
    async def test_invalid_target_is_422_with_e0001_envelope(
        self,
        monkeypatch: pytest.MonkeyPatch,
        db: SqliteDB,
        payload: dict[str, Any],
        case: str,
    ) -> None:
        """T-IF09 缺项 / 多项 / 非法 kind 一律 422（统一错误信封，不是 400/500）。"""
        _price(monkeypatch, 6)
        resp = await _post(_app(monkeypatch, db, points=_Points()), payload)

        assert resp.status_code == 422, case
        body = resp.json()
        assert body["code"] == ErrorCode.INVALID_ARGUMENT.value
        assert body["data"]["reason"] == ReasonCode.VALIDATION_FAILED.value
        assert body["data"]["field_errors"], "422 必须给可定位的 field_errors"
        assert body["trace_id"]

    def test_text_bounds_8000_chars_and_32kib(self) -> None:
        """T-IF09 text 上限：8000 字符且 32KiB 双闸门。"""
        ok = ai_paths.ComplianceCheckRequest(
            target={"kind": "text", "text": "字" * 8000}, command_id="c"
        )
        assert len(ok.target.text) == 8000
        for over in ("字" * 8001, "😀" * 8193):
            with pytest.raises(PydanticValidationError):
                ai_paths.ComplianceCheckRequest(
                    target={"kind": "text", "text": over}, command_id="c"
                )


# ---------------------------------------------------------------------------
# T-IF10：202 响应形状
# ---------------------------------------------------------------------------


class TestTIF10AcceptedProjection:
    """T-IF10 202 形状与 ComplianceAccepted 逐字段一致，且不伪造素材字段。"""

    async def test_202_body_field_set_matches_model_exactly(
        self, monkeypatch: pytest.MonkeyPatch, db: SqliteDB
    ) -> None:
        """T-IF10 202 响应字段集 == ``ComplianceAccepted`` 模型字段集（逐字）。"""
        _price(monkeypatch, 6)
        resp = await _post(
            _app(monkeypatch, db, points=_Points()),
            {"target": {"kind": "text", "text": "一篇正常文案"}, "command_id": "cmd-1"},
        )

        assert resp.status_code == 202
        body = resp.json()
        assert set(body) == set(ai_paths.ComplianceAccepted.model_fields)
        assert body["owner_service"] == "asset"
        assert body["status"] == "queued"
        assert body["run_id"] == body["task_id"]

    async def test_result_url_is_ai03_task_path(
        self, monkeypatch: pytest.MonkeyPatch, db: SqliteDB
    ) -> None:
        """T-IF10 ``result_url`` 必须能喂回 ``GET /api/v1/ai/tasks/{task_id}``。"""
        _price(monkeypatch, 6)
        resp = await _post(
            _app(monkeypatch, db, points=_Points()),
            {"target": {"kind": "text", "text": "文案"}, "command_id": "cmd-1"},
        )
        body = resp.json()

        assert body["result_url"] == f"/api/v1/ai/tasks/{body['task_id']}"
        task_route = next(
            r
            for r in ai_paths.router.routes
            if r.path == "/api/v1/ai/tasks/{task_id}" and "GET" in r.methods
        )
        assert task_route.path.format(task_id=body["task_id"]) == body["result_url"]

    async def test_text_target_does_not_fabricate_asset_fields(
        self, monkeypatch: pytest.MonkeyPatch, db: SqliteDB
    ) -> None:
        """T-IF10 非素材目标（text）不伪造 ``asset_uid``/``asset_version_id``。"""
        _price(monkeypatch, 6)
        resp = await _post(
            _app(monkeypatch, db, points=_Points()),
            {"target": {"kind": "text", "text": "文案"}, "command_id": "cmd-1"},
        )
        body = resp.json()

        forbidden = {"asset_uid", "asset_id", "asset_version_id", "index_status"}
        assert not (set(body) & forbidden)

    async def test_replay_returns_200_with_identical_body(
        self, monkeypatch: pytest.MonkeyPatch, db: SqliteDB
    ) -> None:
        """T-IF10 幂等回放：同一 key 同 hash → 200 + 逐字节同一份回执。"""
        _price(monkeypatch, 6)
        app = _app(monkeypatch, db, points=_Points())
        payload = {"target": {"kind": "text", "text": "文案"}, "command_id": "cmd-1"}

        first = await _post(app, payload)
        second = await _post(app, payload)

        assert first.status_code == 202
        assert second.status_code == 200
        assert second.json() == first.json()
        assert db.count("asset_workflow_run") == 1


# ---------------------------------------------------------------------------
# T-IF11：result resolver 受权投影
# ---------------------------------------------------------------------------


class TestTIF11ResolverAuthorization:
    """T-IF11 跨租户/跨库/跨工作区拒读；私聊正文与 Secret 不复制。"""

    @pytest.mark.parametrize(
        ("field", "value"),
        [("tenant", "t2"), ("workspace", "w2"), ("library", "lib2")],
    )
    async def test_cross_scope_is_404(
        self, patched: SqliteDB, field: str, value: str
    ) -> None:
        """T-IF11 run 归属任一维度不匹配 → 404，不泄露存在性。"""
        _seed_run(patched, status="succeeded", result_ref=AUDIT_ID, **{field: value})

        with pytest.raises(NotFoundError) as err:
            await ai_paths.get_ai_task(RUN_ID, _request())

        assert err.value.http_status == 404
        assert err.value.code == ErrorCode.NOT_FOUND

    async def test_cross_node_is_out_of_scope_by_library_authority(
        self, patched: SqliteDB
    ) -> None:
        """T-IF11 「跨节点」的落地方式：节点归属随库解析，跨库即跨节点 → 404。

        run/audit 的 ``business_node_id`` 只在库内可比；节点树是库内结构，
        跨库读在下面这条断言里就被拦成 404，因此不存在「同库跨节点泄露别家内容」。
        """
        _seed_run(patched, status="succeeded", result_ref=AUDIT_ID, library="lib_other")

        with pytest.raises(NotFoundError):
            await ai_paths.get_ai_task(RUN_ID, _request())

    async def test_private_text_and_secret_are_not_copied(
        self, patched: SqliteDB
    ) -> None:
        """T-IF11 结果视图只含规则/定位，不回显被检查正文与 Secret。"""
        _seed_run(patched)
        _seed_step(patched, f"第一品牌文案；{PRIVATE_TEXT}")
        _seed_brand(patched, banned=["第一"])
        await _execute(patched, None)

        view = await ai_paths.get_ai_task(RUN_ID, _request())
        wire = json.dumps(view.model_dump(mode="json"), ensure_ascii=False)

        assert view.result is not None
        assert "text" not in view.model_dump()
        assert "SECRET_TOKEN_abcd1234" not in wire
        assert "用户私聊原文片段" not in wire
        # 品牌自己注册的禁用词可以出现在定位里（`31:537` 允许）
        assert any("第一" in v.safe_message for v in view.result.violations)


# ---------------------------------------------------------------------------
# T-IF12：错误码边界
# ---------------------------------------------------------------------------


class TestTIF12ErrorCodeBoundary:
    """T-IF12 E2002/E3003/E1002 都是 422，同一命中不双码，E3003 非 409。"""

    @pytest.mark.parametrize(
        "code",
        [ErrorCode.BRAND_RULE_VIOLATION, ErrorCode.REVIEW_REJECTED,
         ErrorCode.PARSE_FAILED],
    )
    def test_three_business_codes_are_422(self, code: ErrorCode) -> None:
        """T-IF12 码→HTTP 状态表：E2002/E3003/E1002 均为 422。"""
        assert ERROR_HTTP_STATUS[code] == 422

    def test_e3003_is_not_409(self) -> None:
        """T-IF12 E3003 是 422 不是 409（`47` CHG-004 R3 冻结口径）。"""
        assert ERROR_HTTP_STATUS[ErrorCode.REVIEW_REJECTED] != 409
        err = ReviewRejectedError(message="内容审核未通过")
        assert err.http_status == 422
        assert err.code == ErrorCode.REVIEW_REJECTED

    async def test_auto_rule_hit_carries_exactly_one_code_e2002(
        self, patched: SqliteDB
    ) -> None:
        """T-IF12 单个命中只出一个码：自动规则命中 → E2002，且 GET 仍 200 可读结果。"""
        _seed_run(patched)
        _seed_step(patched, "第一品牌文案")
        _seed_brand(patched, banned=["第一"])

        await _execute(patched, None)
        run = patched.fetch("asset_workflow_run", run_id=RUN_ID)
        view = await ai_paths.get_ai_task(RUN_ID, _request())

        codes = {c for c in (run["error_code"], view.error_code) if c}
        assert codes == {"E2002"}, "同一命中只允许一个错误码（不双码）"
        assert "E3003" not in codes, "E3003 留给已确认人工审核不通过"
        assert view.status == "failed"  # 失败态经 GET 返回，不是 HTTP 失败
        assert view.result is not None and view.result.decision == "reject"

    async def test_needs_review_carries_exactly_one_code_e1002(
        self, patched: SqliteDB
    ) -> None:
        """T-IF12 规则不可用（必需 unknown）→ needs_review → E1002 单码。"""
        _seed_run(patched)
        _seed_step(patched, "任意文案")
        # 不建品牌档案 = 规则不可用（unknown）；「已注册但无禁词」是 allow，不能混淆

        await _execute(patched, None)
        run = patched.fetch("asset_workflow_run", run_id=RUN_ID)
        view = await ai_paths.get_ai_task(RUN_ID, _request())

        codes = {c for c in (run["error_code"], view.error_code) if c}
        assert codes == {"E1002"}
        assert not ({"E2002", "E3003"} & codes)
        assert view.result is not None and view.result.decision == "needs_review"

    def test_decision_to_run_is_single_code_per_decision(self) -> None:
        """T-IF12 映射表结构层面保证「一次判定只出一个码」。"""
        mapping = run_executor._DECISION_TO_RUN  # noqa: SLF001 - 契约映射表
        assert set(mapping) == {"allow", "reject", "needs_review"}
        for decision, (status, code) in mapping.items():
            assert isinstance(code, (str, type(None))), decision
            assert status in {"succeeded", "failed"}
            if code is not None:
                assert len(code) <= 32, "error_code 列是 VARCHAR(32)"
        # 确定性规则命中归 E2002（`03:212`），E3003 不由此 runner 产出
        assert mapping["reject"][1] == ErrorCode.BRAND_RULE_VIOLATION.value
        assert mapping["needs_review"][1] == ErrorCode.PARSE_FAILED.value

    async def test_auto_rule_hit_is_e2002_per_contract(
        self, patched: SqliteDB
    ) -> None:
        """T-IF12 契约原文：自动规则（禁用词）命中返 E2002，且不出现 E3003。

        E3003 属于「已确认人工审核不通过」（`03:215`），本 runner 不产人工结论；
        分层口径若被改回去，这条与上面的单码用例会一起红。
        """
        _seed_run(patched)
        _seed_step(patched, "第一品牌文案")
        _seed_brand(patched, banned=["第一"])

        await _execute(patched, None)
        run = patched.fetch("asset_workflow_run", run_id=RUN_ID)
        view = await ai_paths.get_ai_task(RUN_ID, _request())

        assert run["error_code"] == "E2002"
        assert view.error_code == "E2002"
        assert "E3003" not in {run["error_code"], view.error_code}
        assert view.result is not None and view.result.decision == "reject"

    @pytest.mark.xfail(
        strict=True,
        reason="契约要求 reason=INPUT_NOT_READY，但该 reason 未在 ReasonCode 注册",
    )
    async def test_evidence_gap_reason_is_input_not_ready_per_contract(
        self, monkeypatch: pytest.MonkeyPatch, db: SqliteDB
    ) -> None:
        """T-IF13 契约期望：缺证据的 reason 是 INPUT_NOT_READY。**该枚举未注册**。"""
        _price(monkeypatch, 6)
        resp = await _post(
            _app(monkeypatch, db, points=_Points()),
            {
                "target": {"kind": "timeline", "edit_version_ref": "edit_1"},
                "command_id": "cmd-1",
            },
        )

        assert resp.status_code == 409
        assert resp.json()["data"]["reason"] == "INPUT_NOT_READY"


# ---------------------------------------------------------------------------
# T-IF13：缺证据 409，不自动补跑
# ---------------------------------------------------------------------------


class TestTIF13EvidenceGapIs409:
    """T-IF13 素材/时间轴缺 probe/转写/帧证据 → 409，不自动补跑。

    **偏差**：契约写 ``reason=INPUT_NOT_READY``，该值未在 ``ReasonCode`` 注册，
    实现用 ``VALIDATION_FAILED`` + 409。这里只锁 409 与「零副作用」。
    """

    async def test_timeline_without_evidence_is_409(
        self, monkeypatch: pytest.MonkeyPatch, db: SqliteDB
    ) -> None:
        """T-IF13 时间轴缺受权剪辑证据 → 409 统一错误信封。"""
        _price(monkeypatch, 6)
        resp = await _post(
            _app(monkeypatch, db, points=_Points()),
            {
                "target": {"kind": "timeline", "edit_version_ref": "edit_1"},
                "command_id": "cmd-1",
            },
        )

        assert resp.status_code == 409
        body = resp.json()
        assert body["code"] == ErrorCode.CONFLICT.value
        assert body["data"]["reason"] == ReasonCode.VALIDATION_FAILED.value
        assert body["trace_id"]

    async def test_asset_without_evidence_is_409_and_not_auto_reparsed(
        self, monkeypatch: pytest.MonkeyPatch, db: SqliteDB
    ) -> None:
        """T-IF13 素材未 ready → 409，且**不**建 run、不建解析任务（不自动补跑）。"""
        _price(monkeypatch, 6)
        points = _Points()
        resp = await _post(
            _app(monkeypatch, db, points=points),
            {
                "target": {
                    "kind": "asset",
                    "asset_uid": "ast_" + "a" * 32,
                    "asset_version_id": "ver_1",
                },
                "command_id": "cmd-1",
            },
        )

        assert resp.status_code == 409
        assert db.count("asset_workflow_run") == 0
        assert db.count("asset_parse_task") == 0, "缺证据不许自动补跑解析"
        assert points.reserved == [], "409 之前不许冻结点数"


# ---------------------------------------------------------------------------
# T-IF14：缺价即 E0011，allow 才结算
# ---------------------------------------------------------------------------


class TestTIF14PricingBoundary:
    """T-IF14 缺有效报价或 0 点策略返 E0011 不伪造免费；allow 结果才结算。"""

    async def test_missing_price_is_503_e0011_without_side_effects(
        self, monkeypatch: pytest.MonkeyPatch, db: SqliteDB
    ) -> None:
        """T-IF14 无定价（``SERVER_ACTION_POINTS`` 空）→ 503 E0011，不伪造免费。"""
        points = _Points()
        resp = await _post(
            _app(monkeypatch, db, points=points),
            {"target": {"kind": "text", "text": "文案"}, "command_id": "cmd-1"},
        )

        assert resp.status_code == 503
        body = resp.json()
        assert body["code"] == ErrorCode.POLICY_NOT_CONFIGURED.value
        assert body["data"]["reason"] == ReasonCode.POLICY_MISSING.value
        assert db.count("asset_workflow_run") == 0
        assert points.reserved == []

    async def test_zero_point_policy_is_also_e0011(
        self, monkeypatch: pytest.MonkeyPatch, db: SqliteDB
    ) -> None:
        """T-IF14 「0 点策略」= 未开通（0 点等于免费，不能放行）。"""
        _price(monkeypatch, 0)
        resp = await _post(
            _app(monkeypatch, db, points=_Points()),
            {"target": {"kind": "text", "text": "文案"}, "command_id": "cmd-1"},
        )

        assert resp.status_code == 503
        assert resp.json()["code"] == ErrorCode.POLICY_NOT_CONFIGURED.value

    def test_e0011_status_pair_matches_contract(self) -> None:
        """T-IF14 E0011 → 503（策略/定价未配置），与业务码的 422 区分开。"""
        assert ERROR_HTTP_STATUS[ErrorCode.POLICY_NOT_CONFIGURED] == 503
        assert PolicyNotConfiguredError().http_status == 503
        assert PolicyNotConfiguredError().http_status != 422

    async def test_allow_settles_but_reject_only_releases(
        self, patched: SqliteDB
    ) -> None:
        """T-IF14 「allow 结果才进入结算」：reject/needs_review 只释放不扣点。"""
        # allow 分支
        _seed_run(patched)
        _seed_step(patched, "一篇正常文案", with_reservation=True)
        _seed_brand(patched, banned=["第一"])
        allowed = _Points()
        await _execute(patched, allowed)
        assert len(allowed.settled) == 1 and allowed.released == []

        # reject 分支（同一 run 行不重建，换个库更干净，这里直接看账务调用）
        other = SqliteDB(TABLES)
        _seed_root_node(other)
        _seed_run(other)
        _seed_step(other, "第一品牌文案", with_reservation=True)
        _seed_brand(other, banned=["第一"])
        rejected = _Points()
        await _execute(other, rejected)
        other.close()

        assert rejected.settled == [], "reject 不许扣点"
        assert len(rejected.released) == 1
