"""C10（R5-4a）回归：对外 DTO 的 revision / seq 以十进制字符串出线。

## 为什么必须有这组护栏

`26` 中 ``revision`` / ``*_revision`` / ``seq`` 全是 ``BIGINT UNSIGNED``，
而浏览器 ``JSON.parse`` 只有 IEEE-754 双精度：``9007199254740992``（2^53）
与 ``9007199254740993``（2^53+1）解析后**相等**。FastAPI 若把 ``revision: int``
直接序列化成 JSON number，客户端拿到的两个修订号就变成同一个值，
回传 ``If-Match`` / ``expected_revision`` 时 CAS 无法区分——旧版本会被当成新版本。

`31:8` §1 规定 JSON 内 BIGINT 一律十进制字符串。本文件同时固定：

1. 输出：``model_dump(mode="json")`` 与真实 FastAPI 响应里 revision 为十进制字符串；
   ``model_dump(mode="python")`` 仍为 int（内部 SQL/CAS 不受影响）。
2. 输入：接受旧前端 JSON 整数与正十进制字符串，内部同一 int；拒绝
   ``"0123"`` / ``"-1"`` / ``true`` / ``1.0`` / ``"1e3"`` / 超 ``2^64-1``。
3. 相邻大整数在 JSON 往返、If-Match 头解析、真实 CAS UPDATE 路径仍可区分。
4. 静态扫描：``modules/*/api`` 不再有 ``revision: int`` / ``seq: int`` 的 DTO 字段。

## 变异验证（把修复改回去用例应红）

- 把 ``revision.py`` 的 ``PlainSerializer(..., when_used="json")`` 去掉：
  ``test_adjacent_bigints_stay_distinct_after_json_roundtrip`` 与
  ``test_real_dto_serialized_as_string_through_fastapi_response_model`` 立刻红。
- 把 ``_parse_revision_value`` 换回宽松 ``int(value)``：
  ``test_rejects_non_decimal_or_out_of_range_inputs`` 对 ``"0123"``/``True``/``1.0`` 红。
- 把某个 DTO 的 ``RevisionInt`` 改回 ``int``：
  ``test_no_int_revision_fields_remain_in_api_dtos`` 红。
"""

from __future__ import annotations

import ast
import asyncio
import json
import pathlib
import re
import typing
from datetime import UTC, datetime

import pytest
from fastapi import FastAPI
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from starlette.requests import Request

from sparkrise.common.contracts.errors import ConflictError, ValidationError as AppValidationError
from sparkrise.common.contracts.revision import (
    UINT64_MAX,
    RevisionInt,
    parse_revision_str,
)
from sparkrise.common.db_cas import CasSpec, cas_update
from sparkrise.modules.account.api.admin_routes import TenantSummary
from sparkrise.modules.account.api.routes.billing import PointsAccountView
from sparkrise.modules.asset.api.routes.assets import AssetView
from sparkrise.modules.asset.api.routes.brands import BrandView
from sparkrise.modules.conversation.api.routes.conversation import (
    ConversationView,
    MessageView,
)
from sparkrise.modules.distribution.api.routes.publishing import PublishTaskView
from sparkrise.modules.insight.api.routes.reports import ApplyRequest, ReportView
from sparkrise.modules.plan.api.routes.plans import PlanView
from sparkrise.modules.plan.api.routes.shared import if_match_revision
from sparkrise.modules.production.api.routes.tasks import (
    GenerationTaskAccepted,
    GenerationTaskSummary,
)
from tests.unit._sqlite_session import SqliteDB

#: 2^53：JS Number 能精确表示的最大整数 + 1，JSON number 的分水岭。
BIG_LOW = 9007199254740992
#: 2^53 + 1：与 BIG_LOW 在 IEEE-754 双精度下是同一个值。
BIG_HIGH = 9007199254740993

NOW = datetime(2026, 12, 21, 8, 0, tzinfo=UTC)


class _RevisionModel(BaseModel):
    """最小探针模型：同时带无约束、``ge=1`` 与可选三种形态。"""

    model_config = ConfigDict(extra="forbid")

    revision: RevisionInt
    expected: RevisionInt = Field(ge=1)
    maybe: RevisionInt | None = None


# ---------------------------------------------------------------------------
# 1. 输出：python 模式 int，json 模式十进制字符串
# ---------------------------------------------------------------------------


def test_python_dump_stays_int_and_json_dump_is_decimal_string() -> None:
    model = _RevisionModel.model_validate(
        {"revision": BIG_HIGH, "expected": "3", "maybe": "0"}
    )
    # 内部仍是 Python int：既有 SQL/CAS 比较、幂等摘要不需要改动
    assert type(model.revision) is int and model.revision == BIG_HIGH
    assert type(model.expected) is int and model.expected == 3
    assert type(model.maybe) is int and model.maybe == 0

    assert model.model_dump() == {
        "revision": BIG_HIGH,
        "expected": 3,
        "maybe": 0,
    }
    assert model.model_dump(mode="python") == {
        "revision": BIG_HIGH,
        "expected": 3,
        "maybe": 0,
    }
    assert model.model_dump(mode="json") == {
        "revision": str(BIG_HIGH),
        "expected": "3",
        "maybe": "0",
    }
    # model_dump_json 走 JSON 序列化：必须带引号
    assert json.loads(model.model_dump_json())["revision"] == str(BIG_HIGH)


def test_adjacent_bigints_stay_distinct_after_json_roundtrip() -> None:
    low = _RevisionModel.model_validate({"revision": BIG_LOW, "expected": 1})
    high = _RevisionModel.model_validate({"revision": BIG_HIGH, "expected": 1})

    raw_low = json.loads(json.dumps(low.model_dump(mode="json")))["revision"]
    raw_high = json.loads(json.dumps(high.model_dump(mode="json")))["revision"]

    # 两个 JSON 字符串不相等，经 json.loads 后仍不相等
    assert isinstance(raw_low, str) and isinstance(raw_high, str)
    assert raw_low == "9007199254740992"
    assert raw_high == "9007199254740993"
    assert raw_low != raw_high
    # 回传后再解析，仍是原来那个内部整数
    assert parse_revision_str(raw_low) == BIG_LOW
    assert parse_revision_str(raw_high) == BIG_HIGH
    assert parse_revision_str(raw_low) != parse_revision_str(raw_high)

    # 反例（为什么必须字符串）：浏览器 JSON.parse 把 number 解成 IEEE-754 双精度，
    # 两个相邻修订号会塌成同一个浮点数；Python 的 json 虽保精度，前端不能依赖它。
    assert float(BIG_LOW) == float(BIG_HIGH)
    assert int(float(BIG_HIGH)) == BIG_LOW


# ---------------------------------------------------------------------------
# 2. 输入：int/str 两收，内部同值；非法值拒绝
# ---------------------------------------------------------------------------


def test_request_accepts_int_and_decimal_string_as_same_internal_int() -> None:
    from_str = _RevisionModel.model_validate(
        {"revision": str(BIG_HIGH), "expected": 1}
    )
    from_int = _RevisionModel.model_validate({"revision": BIG_HIGH, "expected": 1})

    assert from_str.revision == from_int.revision == BIG_HIGH
    assert type(from_str.revision) is int
    assert type(from_int.revision) is int

    adjacent = _RevisionModel.model_validate({"revision": str(BIG_LOW), "expected": 1})
    assert adjacent.revision != from_str.revision


def test_boundaries_zero_and_uint64_max_are_accepted() -> None:
    assert _RevisionModel.model_validate({"revision": 0, "expected": 1}).revision == 0
    assert _RevisionModel.model_validate({"revision": "0", "expected": 1}).revision == 0
    maximum = _RevisionModel.model_validate(
        {"revision": UINT64_MAX, "expected": str(UINT64_MAX)}
    )
    assert maximum.revision == UINT64_MAX
    assert maximum.expected == UINT64_MAX
    assert maximum.model_dump(mode="json") == {
        "revision": "18446744073709551615",
        "expected": "18446744073709551615",
        "maybe": None,
    }


@pytest.mark.parametrize(
    "raw",
    [
        "0123",  # 前导零
        "-1",  # 负数
        "-0",
        True,
        False,
        1.0,  # 浮点（JSON 1.0 解析为 float）
        "1.5",
        1.5,
        "1e3",  # 科学计数法
        "0x10",
        " 1",
        "1 ",
        "+1",
        "",
        None,
        [1],
        {"v": 1},
        UINT64_MAX + 1,
        "18446744073709551616",  # > 2^64-1
        "9" * 30,
    ],
)
def test_rejects_non_decimal_or_out_of_range_inputs(raw: object) -> None:
    with pytest.raises(ValidationError):
        _RevisionModel.model_validate({"revision": raw, "expected": 1})


def test_rejects_non_positive_or_bad_expected_with_field_ge() -> None:
    # ge=1 约束仍生效（0/"0"/负数被拒）
    for bad in (0, "0", -1, "-1", "0123", True, 1.0, "1e3"):
        with pytest.raises(ValidationError):
            _RevisionModel.model_validate({"revision": 1, "expected": bad})
    # 可选字段同样按 RevisionInt 校验
    with pytest.raises(ValidationError):
        _RevisionModel.model_validate({"revision": 1, "expected": 1, "maybe": "abc"})


def test_parse_revision_str_is_shared_parser() -> None:
    assert parse_revision_str("3") == 3
    assert parse_revision_str(3) == 3
    assert parse_revision_str("0") == 0
    assert parse_revision_str(str(UINT64_MAX)) == UINT64_MAX
    for bad in ("0123", "-1", "1e3", " 3", "", True, 1.0, UINT64_MAX + 1):
        with pytest.raises(ValueError):
            parse_revision_str(bad)


# ---------------------------------------------------------------------------
# 3. If-Match 与真实 CAS 路径：相邻大整数可区分，428 语义不变
# ---------------------------------------------------------------------------


def _request_with_if_match(value: str | None) -> Request:
    headers = [] if value is None else [(b"if-match", value.encode("ascii"))]
    return Request({"type": "http", "method": "PATCH", "path": "/", "headers": headers})


def test_if_match_header_keeps_adjacent_bigints_distinct() -> None:
    parsed_low = if_match_revision(_request_with_if_match(str(BIG_LOW)))
    parsed_high = if_match_revision(_request_with_if_match(str(BIG_HIGH)))
    assert parsed_low == BIG_LOW and parsed_high == BIG_HIGH
    assert parsed_low != parsed_high

    # 标准 ETag 引号写法继续可用
    assert if_match_revision(_request_with_if_match(f'"{BIG_HIGH}"')) == BIG_HIGH
    # 非法头仍是 422（E0001），不静默当 0
    with pytest.raises(AppValidationError):
        if_match_revision(_request_with_if_match("abc"))


def test_if_match_missing_header_still_428() -> None:
    with pytest.raises(AppValidationError) as excinfo:
        if_match_revision(_request_with_if_match(None))
    assert excinfo.value.http_status == 428


def test_cas_update_distinguishes_adjacent_bigints() -> None:
    """真实 ``cas_update``：expected=2^53 不能改到 revision=2^53+1 的行。

    变异验证：若 DTO 用 float 截断（2^53+1 → 2^53），第二个请求会被误放行、
    第一个请求反而 409——本用例两条断言都会红。
    """
    requested_low = _RevisionModel.model_validate(
        {"revision": str(BIG_LOW), "expected": 1}
    )
    requested_high = _RevisionModel.model_validate(
        {"revision": str(BIG_HIGH), "expected": 1}
    )

    db = SqliteDB(tables=())
    try:
        db.conn.execute(
            'CREATE TABLE "cas_probe" ("id" TEXT, "note" TEXT, "revision" INTEGER, "updated_at" TEXT)'
        )
        db.seed("cas_probe", id="p1", note="old", revision=BIG_HIGH, updated_at="2026-12-21T00:00:00")
        spec = CasSpec(table="cas_probe", scope={"id": "p1"}, assignments={"note": "new"})

        async def _scenario() -> None:
            async with db.session_factory()() as session:
                # 2^53 与行上的 2^53+1 不等 → 必须 409/ConflictError
                with pytest.raises(ConflictError):
                    await cas_update(
                        session, spec, expected_revision=requested_low.revision
                    )
                assert db.fetch("cas_probe", id="p1")["revision"] == BIG_HIGH
                # 精确匹配 2^53+1 → 成功并递增到 2^53+2
                await cas_update(
                    session, spec, expected_revision=requested_high.revision
                )

        asyncio.run(_scenario())
        row = db.fetch("cas_probe", id="p1")
        assert row is not None
        assert row["note"] == "new"
        assert row["revision"] == BIG_HIGH + 1
    finally:
        db.close()


# ---------------------------------------------------------------------------
# 4. 真实 DTO / 路由响应抽样：每模块至少一个
# ---------------------------------------------------------------------------


def _sample_dtos() -> list[tuple[str, BaseModel, dict[str, str]]]:
    """(标签, 真实 DTO 实例, {字段名: 期望的 JSON 字符串})。"""
    samples: list[tuple[str, BaseModel, dict[str, str]]] = [
        (
            "asset.brand",
            BrandView(
                brand_id="br_1",
                node_id="node_1",
                name=None,
                banned_words={},
                colors=[],
                slogan=None,
                tone_tags=[],
                target_audience=None,
                banned_words_zh=[],
                banned_words_en=[],
                brand_colors=[],
                font_spec=None,
                logo_rules={},
                auth_channels=[],
                industry=None,
                revision=BIG_HIGH,
                tree_revision=BIG_LOW,
                created_at=NOW,
                updated_at=NOW,
            ),
            {"revision": str(BIG_HIGH), "tree_revision": str(BIG_LOW)},
        ),
        (
            "asset.asset",
            AssetView(
                asset_id="ast_1",
                library_id="lib_1",
                business_node_id="node_1",
                category_id=None,
                asset_type="video",
                file_key="k",
                sha256_hex="0" * 64,
                size_bytes=1,
                duration_sec=1.0,
                status="ready",
                version=1,
                uploader="acc_1",
                rights_status="owned",
                tags=[],
                ai_tags=[],
                license=None,
                auth_expire=None,
                channels=[],
                commercial=False,
                angles_3d=[],
                project_tags=[],
                degraded=False,
                error_code=None,
                current_version_id=None,
                revision=BIG_HIGH,
                created_at=NOW,
                updated_at=NOW,
            ),
            {"revision": str(BIG_HIGH)},
        ),
        (
            "plan.plan",
            PlanView(
                plan_id="pln_1",
                product_stage="launch",
                audience="a",
                scenes=[],
                selling_points=["s"],
                content_style={},
                platforms=[],
                plan_period="p",
                period_start=None,
                period_end=None,
                status="draft",
                budget=None,
                pricing_currency=None,
                knowledge_ids=[],
                brand_constraints=None,
                custom_fields={},
                workflow_run_id=None,
                revision=BIG_HIGH,
                confirmed_at=None,
                created_at=NOW,
                updated_at=NOW,
            ),
            {"revision": str(BIG_HIGH)},
        ),
        (
            "insight.report",
            ReportView(
                report_id="rpt_1",
                report_type="iteration",
                target_id="content_1",
                conclusion=None,
                evidence_status="ready",
                evidence=[],
                data_hash=None,
                model_version_id=None,
                prompt_version_id=None,
                result_schema_version="v1",
                revision=BIG_HIGH,
                created_at=NOW,
            ),
            {"revision": str(BIG_HIGH)},
        ),
        (
            "account.points",
            PointsAccountView(
                points_account_id="pa_1",
                scope_kind="tenant",
                scope_key="tenant:t1",
                total_points=10,
                reserved_points=0,
                available_points=10,
                revision=BIG_HIGH,
            ),
            {"revision": str(BIG_HIGH)},
        ),
        (
            "production.task",
            GenerationTaskAccepted(
                task_id="task_1",
                workflow_run_id="run_1",
                status="queued",
                cost_points=1,
                points_reservation_id=None,
                revision=BIG_HIGH,
                accepted=True,
                note="",
                owner_service="production",
                run_id="run_1",
                status_url="/api/v1/production/runs/run_1",
                events_url="/api/v1/production/runs/run_1/events",
            ),
            {"revision": str(BIG_HIGH)},
        ),
        (
            "production.task_summary",
            GenerationTaskSummary(
                task_id="task_1",
                content_id="content_1",
                mode="text_to_video",
                ratio="9:16",
                status="queued",
                progress=0,
                cost_points=1,
                artifact_id=None,
                has_output=False,
                error_code=None,
                created_at=NOW,
                finished_at=None,
                revision=BIG_LOW,
            ),
            {"revision": str(BIG_LOW)},
        ),
        (
            "conversation.conversation",
            ConversationView(
                conversation_id="conv_1",
                title="t",
                status="active",
                workspace_id="ws_1",
                library_id="lib_1",
                business_node_id="node_1",
                created_at=NOW,
                revision=BIG_HIGH,
            ),
            {"revision": str(BIG_HIGH)},
        ),
        (
            "conversation.message",
            MessageView(
                message_id="msg_1",
                turn_id="turn_1",
                seq="7",
                revision=BIG_HIGH,
                conversation_id="conv_1",
                role="user",
                status="committed",
                content_text="hi",
                citations=[],
                redacted_at=None,
                created_at=NOW,
            ),
            {"revision": str(BIG_HIGH)},
        ),
        (
            "admin.tenant",
            TenantSummary(
                tenant_id="t_1",
                name="n",
                status="active",
                revision=BIG_HIGH,
                settings_version="v1",
                created_at="2026-12-21T00:00:00Z",
                updated_at="2026-12-21T00:00:00Z",
            ),
            {"revision": str(BIG_HIGH)},
        ),
        (
            "distribution.publish_task",
            PublishTaskView(
                publish_id="pub_1",
                platform="douyin",
                platform_account_id="pa_1",
                content_id="content_1",
                batch_id="batch_1",
                title=None,
                publish_command_id="cmd_1",
                status="queued",
                outcome_state="pending",
                artifact_id="art_1",
                artifact_revision=BIG_HIGH,
                revision=BIG_LOW,
                published_url=None,
                error_code=None,
                workflow_run_id="run_pub_1",
                created_at=NOW,
            ),
            {"artifact_revision": str(BIG_HIGH), "revision": str(BIG_LOW)},
        ),
    ]
    return samples


_SAMPLES = _sample_dtos()


@pytest.mark.parametrize(
    ("label", "dto", "expected"),
    _SAMPLES,
    ids=[sample[0] for sample in _SAMPLES],
)
def test_real_dto_json_dump_uses_decimal_strings(
    label: str, dto: BaseModel, expected: dict[str, str]
) -> None:
    python_dump = dto.model_dump(mode="python")
    json_dump = dto.model_dump(mode="json")
    assert json_dump is not None
    for field, want in expected.items():
        assert json_dump[field] == want, f"{label}.{field}"
        assert isinstance(json_dump[field], str), f"{label}.{field}"
        # 内部仍是 int（不是字符串）：SQL/CAS/幂等摘要沿用原类型
        assert type(python_dump[field]) is int, f"{label}.{field}"
    if isinstance(dto, MessageView):
        # 消息 seq 早已是十进制字符串（非本卡新改，但同样是 BIGINT 出线约定）
        assert json_dump["seq"] == python_dump["seq"] == "7"


def test_real_dto_serialized_as_string_through_fastapi_response_model() -> None:
    """用 FastAPI 真实响应模型机制（TestClient）确认线上 JSON 是字符串。"""
    app = FastAPI()
    samples = _sample_dtos()

    def _make_handler(instance: BaseModel):
        async def _handler():  # noqa: ANN202
            return instance

        return _handler

    for index, (_label, dto, _expected) in enumerate(samples):
        app.add_api_route(
            f"/sample/{index}",
            _make_handler(dto),
            response_model=type(dto),
            methods=["GET"],
        )

    client = TestClient(app)
    for index, (label, dto, expected) in enumerate(samples):
        response = client.get(f"/sample/{index}")
        assert response.status_code == 200, label
        payload = response.json()
        for field, want in expected.items():
            assert payload[field] == want, f"{label}.{field}"
            assert isinstance(payload[field], str), f"{label}.{field}"

    # 相邻大整数在 HTTP 响应文本里就是两个不同字符串
    raw_text = "\n".join(client.get(f"/sample/{i}").text for i in range(len(samples)))
    assert '"revision":"9007199254740993"' in raw_text
    assert '"revision":"9007199254740992"' in raw_text


def _model_classes_in(tp: object, seen: set[object] | None = None) -> set[type]:
    """收集响应模型（含 Page/列表包裹与嵌套模型）引用到的所有 Pydantic 类。"""
    seen = seen if seen is not None else set()
    if tp in seen:
        return set()
    seen.add(tp)
    found: set[type] = set()
    if isinstance(tp, type) and issubclass(tp, BaseModel):
        found.add(tp)
        for field in tp.model_fields.values():
            found |= _model_classes_in(field.annotation, seen)
    for arg in typing.get_args(tp):
        found |= _model_classes_in(arg, seen)
    return found


def test_sampled_dtos_are_real_production_response_models() -> None:
    """抽样不是自造模型：每个 DTO 都挂在真实路由的 response_model 上。"""
    from sparkrise.app.main import app as production_app

    referenced: set[type] = set()
    for route in production_app.routes:
        if isinstance(route, APIRoute) and route.response_model is not None:
            referenced |= _model_classes_in(route.response_model)

    for label, dto, _expected in _sample_dtos():
        assert type(dto) in referenced, f"{label} 不是任何生产路由的响应模型"


def test_insight_apply_request_accepts_int_and_str_through_http() -> None:
    """IN-07 请求 DTO：正十进制字符串与旧 number 都收，非法值 422。"""
    app = FastAPI()

    class _Echo(BaseModel):
        target_plan_revision: RevisionInt

    @app.post("/apply", response_model=_Echo)
    async def _apply(body: ApplyRequest) -> _Echo:  # noqa: ANN202
        return _Echo(target_plan_revision=body.target_plan_revision)

    client = TestClient(app)
    for wire in (str(BIG_HIGH), BIG_HIGH):
        response = client.post(
            "/apply",
            json={
                "target_plan_id": "pln_1",
                "target_plan_revision": wire,
                "confirmed": True,
            },
        )
        assert response.status_code == 200, wire
        assert response.json() == {"target_plan_revision": str(BIG_HIGH)}

    # 相邻值仍不同；非法输入经 HTTP 是 422
    distinct = client.post(
        "/apply",
        json={
            "target_plan_id": "pln_1",
            "target_plan_revision": str(BIG_LOW),
            "confirmed": True,
        },
    )
    assert distinct.json()["target_plan_revision"] == str(BIG_LOW)

    for bad in ("0123", "-1", "1e3", True):
        rejected = client.post(
            "/apply",
            json={
                "target_plan_id": "pln_1",
                "target_plan_revision": bad,
                "confirmed": True,
            },
        )
        assert rejected.status_code == 422, bad

    # 模型层内部值仍是 int，供路由/幂等摘要/SQL 比较
    parsed = ApplyRequest(
        target_plan_id="pln_1", target_plan_revision=str(BIG_HIGH), confirmed=True
    )
    assert type(parsed.target_plan_revision) is int
    assert parsed.target_plan_revision == BIG_HIGH
    assert parsed.model_dump(mode="json")["target_plan_revision"] == str(BIG_HIGH)


# ---------------------------------------------------------------------------
# 5. 静态扫描：api DTO 不再有 revision: int / seq: int
# ---------------------------------------------------------------------------

#: 白名单：`(相对路径, 类名, 字段名) -> 依据`。
#:
#: 逐列对照 `26`（并由 `db/ddl-DB-0*.sql` 全量核对）：所有 revision/seq 列均为
#: ``BIGINT UNSIGNED``（上限 2^64-1），没有任何 INT/SMALLINT 的修订号列，
#: 所以白名单**为空**。不要为了绕过扫描往里加条目。
INT_REVISION_WHITELIST: dict[tuple[str, str, str], str] = {}

BACKEND_ROOT = pathlib.Path(__file__).resolve().parents[2]
SRC_ROOT = BACKEND_ROOT / "src" / "sparkrise"

_INT_WORD = re.compile(r"(?<![A-Za-z0-9_])int(?![A-Za-z0-9_])")


def _dto_scan_targets() -> list[pathlib.Path]:
    targets = sorted((SRC_ROOT / "modules").glob("*/api/**/*.py"))
    run_refs = SRC_ROOT / "common" / "contracts" / "run_refs.py"
    if run_refs.exists():
        targets.append(run_refs)
    return targets


def _scan_revision_fields() -> tuple[list[tuple[str, str, str, str]], list[str]]:
    """返回 (所有 revision/seq 的 DTO 字段及其注解, 残留裸 int 的字段描述)。"""
    fields: list[tuple[str, str, str, str]] = []
    offenders: list[str] = []
    for path in _dto_scan_targets():
        rel = path.relative_to(BACKEND_ROOT).as_posix()
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not isinstance(node, ast.ClassDef):
                continue
            for stmt in node.body:
                if not isinstance(stmt, ast.AnnAssign) or not isinstance(stmt.target, ast.Name):
                    continue
                name = stmt.target.id
                if not (name == "seq" or "revision" in name):
                    continue
                ann = ast.unparse(stmt.annotation)
                fields.append((rel, node.name, name, ann))
                if (rel, node.name, name) in INT_REVISION_WHITELIST:
                    continue
                # 裸 int（含 int | None / Optional[int]）而非 RevisionInt
                if _INT_WORD.search(ann):
                    offenders.append(f"{rel}:{node.lineno} {node.name}.{name}: {ann}")
    return fields, offenders


def test_scan_actually_finds_revision_dto_fields() -> None:
    """防扫描器静默失效：必须真的扫到各模块的 revision 字段。"""
    fields, _offenders = _scan_revision_fields()
    assert len(fields) >= 70, len(fields)
    names = {(cls, name) for _rel, cls, name, _ann in fields}
    for expected in (
        ("BrandView", "revision"),
        ("AssetView", "revision"),
        ("PlanView", "revision"),
        ("ReportView", "revision"),
        ("PointsAccountView", "revision"),
        ("GenerationTaskAccepted", "revision"),
        ("ConversationView", "revision"),
        ("TenantSummary", "revision"),
        ("RunSnapshot", "revision"),
    ):
        assert expected in names, expected
    # 真正是行修订号 / 序号的字段，注解里必须出现 RevisionInt
    # （含 ``*_id`` / ``requires_*`` 的 ID/bool 字段不在修订号之列）
    row_revision_fields = [
        (rel, cls, name, ann)
        for rel, cls, name, ann in fields
        if name == "seq"
        or (
            re.search(r"(^|_)(revision|tree_revision|authz_revision)$", name)
            and not name.startswith("requires_")
        )
    ]
    assert len(row_revision_fields) >= 60, len(row_revision_fields)
    # 允许：RevisionInt（本卡统一类型）或早已是 str 的管理端字段（本就输出字符串，
    # 见 admin_routes/admin_operations/admin_configurations 的既有实现）。
    assert [
        item
        for item in row_revision_fields
        if "RevisionInt" not in item[3] and item[3] not in {"str", "str | None"}
    ] == []


def test_no_int_revision_fields_remain_in_api_dtos() -> None:
    _fields, offenders = _scan_revision_fields()
    assert offenders == [], "\n".join(offenders)


def test_whitelist_entries_carry_basis() -> None:
    for key, basis in INT_REVISION_WHITELIST.items():
        assert basis.strip(), key
    assert INT_REVISION_WHITELIST == {}, "26 全列为 BIGINT UNSIGNED，白名单应为空"
