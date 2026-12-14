"""ai 模块仓储契约测试。

真实 MySQL 的 53 项验证已在 WL-146 完成（`/tmp/e2e_ai.py`）。

本文件断言的是**运行时不会报错、只会静默出错**的不变量：
忘写 ``revision = :__rev`` 照样能跑，但并发就失效；
忘清 ``active_parent_slot`` 照样能跑，但父步骤永久卡死。
这类错误必须用源码断言兜住。
"""

from __future__ import annotations

import inspect
from decimal import Decimal
from pathlib import Path

import pytest

from sparkrise.common.contracts.errors import (
    ConflictError,
    InsufficientBudgetError,
    ValidationError,
)
from sparkrise.modules.ai.infrastructure.persistence.repositories import (
    ACCESS_SCOPES,
    BUDGET_STATUS,
    CALLBACK_STATUS,
    CALL_STATUS,
    COST_STATUS,
    ENTRY_KINDS,
    MODEL_STATUS,
    PLATFORM_SCOPE_KEY,
    PROMPT_STATUS,
    PROVIDER_CODES,
    RESERVATION_STATUS,
    RESUME_FORMATS,
    TENANT_SCOPE_PREFIX,
    VERIFICATION_METHODS,
    WORKFLOW_STATUS,
    BudgetAccountRepository,
    BudgetReservationRepository,
    CatalogScope,
    CostEntryRepository,
    ModelVersionRepository,
    PromptVersionRepository,
    ProviderAccountRepository,
    ProviderCallbackRepository,
    ProviderCallRepository,
    WorkflowDefinitionRepository,
    _catalog_scope,
    _currency,
    _j,
    _money,
    tenant_scope_key,
)

AI_FILE = (
    Path(__file__).resolve().parents[2]
    / "src" / "sparkrise" / "modules" / "ai"
    / "infrastructure" / "persistence" / "repositories.py"
)


# ---------------------------------------------------------------------------
# 三层金额模型
# ---------------------------------------------------------------------------


class TestThreeTierMoney:
    """``limit / reserved / spent`` 三层——**本轮最核心的设计**。"""

    def test_available_is_limit_minus_spent_minus_reserved(self) -> None:
        """可用额度公式不能漏项。

        漏 ``reserved`` → 并发时 10 个调用同时通过检查 → 超支；
        漏 ``spent`` → 已花的钱还能再花。
        """
        from sparkrise.modules.ai.infrastructure.persistence.repositories import (
            BudgetSnapshot,
        )

        snap = BudgetSnapshot(
            budget_account_id="b1",
            limit_amount=Decimal("100"),
            spent_amount=Decimal("30"),
            reserved_amount=Decimal("20"),
            currency="CNY",
        )
        assert snap.available == Decimal("50")

    def test_reserve_uses_conditional_update(self) -> None:
        """**冻结必须用条件更新**，不能「先查再改」。

        先查再改在并发下会同时通过检查，之后各自 CHECK 都成立，
        一起花出去就超支了。条件更新由数据库保证原子性。
        """
        src = inspect.getsource(BudgetAccountRepository.reserve_amount)
        assert "spent_amount + reserved_amount + :amt <= limit_amount" in src
        assert "reserved_amount = reserved_amount + :amt" in src

    def test_reserve_requires_active_status(self) -> None:
        """status 不是 active 就不能再冻结（已 exhausted/closed）。"""
        src = inspect.getsource(BudgetAccountRepository.reserve_amount)
        assert "status = 'active'" in src

    def test_reserve_uses_revision_guard(self) -> None:
        src = inspect.getsource(BudgetAccountRepository.reserve_amount)
        assert "revision = revision + 1" in src
        assert "revision = :rev" in src

    def test_insufficient_vs_conflict_distinguished(self) -> None:
        """更新 0 行时要区分「额度不足」和「并发冲突」。

        **都报 ConflictError 是错的**：前端会把「没钱」显示成
        「请刷新重试」，用户永远等不到正确提示。
        """
        src = inspect.getsource(BudgetAccountRepository.reserve_amount)
        assert "InsufficientBudgetError" in src
        assert "snap.available < amt" in src
        assert "ConflictError(message=\"预算账户已被修改，请重试\")" in src

    def test_exhausted_reports_budget_not_conflict(self) -> None:
        """**已 exhausted 也算「额度不足」**。

        账户翻 exhausted 时 ``status = 'active'`` 条件也会让更新 0 行，
        如果只用 status 判断就会误报 ConflictError。
        实现改为「按 available 判断」，这个注释必须保留。
        """
        src = inspect.getsource(BudgetAccountRepository.reserve_amount)
        assert "账户已用尽" in src

    def test_settle_releases_reserved_and_adds_spent(self) -> None:
        """结算：``reserved`` 减冻结额、``spent`` 加实际额。

        两者用**不同的量**：冻结是按预估上限，实际可能更少。
        用冻结额当实际额会多扣钱。
        """
        src = inspect.getsource(BudgetAccountRepository.settle)
        assert "reserved_amount = GREATEST(reserved_amount - :res, 0)" in src
        assert "spent_amount = spent_amount + :act" in src

    def test_settle_does_not_flip_status(self) -> None:
        """**超支不改 status**（`26` DBT-056）。

        文档原文：「实际超估仍记录真实费用、停止新预约并告警，
        **不能用 CHECK 拒绝真实记账**」。

        「停止新预约」由 ``spent + reserved + amt <= limit`` 条件
        自动实现，不需要额外状态。若在这里翻 status：

        | 问题 | 说明 |
        | --- | --- |
        | 补记受阻 | 供应商回调补差、对账调整都必须能正常记账 |
        | 状态机失去表达力 | 没有值能表示「额度用完但仍在正常周期内」 |

        「额度用完」是派生事实（limit − spent − reserved <= 0），
        不是人工状态。
        """
        src = inspect.getsource(BudgetAccountRepository.settle)
        assert "status = 'exhausted'" not in src
        assert "UPDATE ai_budget_account SET status" not in src
        # 仍要告警
        assert "ai.budget.exhausted" in src
        assert "停止新预约" in src

    def test_settle_greatest_prevents_negative(self) -> None:
        """``GREATEST(..., 0)``——防 reserved 变负数。

        重复结算或结算额大于冻结额时，直接减会出现负的冻结额，
        之后 available 就会虚高。
        """
        src = inspect.getsource(BudgetAccountRepository.settle)
        assert "GREATEST" in src

    def test_release_also_greatest(self) -> None:
        src = inspect.getsource(BudgetAccountRepository.release)
        assert "GREATEST(reserved_amount - :amt, 0)" in src

    def test_budget_status_values(self) -> None:
        """``active`` / ``paused`` / ``closed``（`26` DBT-056）。"""
        assert BUDGET_STATUS == {"active", "paused", "closed"}

    def test_no_exhausted_status(self) -> None:
        """**没有 ``exhausted``**——它是派生事实，不是状态。"""
        assert "exhausted" not in BUDGET_STATUS

    def test_reservation_status_values(self) -> None:
        assert RESERVATION_STATUS == {"reserved", "settled", "released", "expired"}


# ---------------------------------------------------------------------------
# active_parent_slot 槽位
# ---------------------------------------------------------------------------


class TestActiveParentSlot:
    """``uk (tenant, caller_service, active_parent_slot)``——防双倍费用。"""

    def test_slot_derived_from_run_and_step(self) -> None:
        """槽位必须由「父运行 + 父步骤」共同派生。

        只用 run_id → 一个 run 只能有一个调用，正常的多步骤流水线全挂；
        只用 step_key → 不同 run 的同名步骤互相阻塞。
        """
        src = inspect.getsource(ProviderCallRepository.create)
        assert 'slot = f"{parent_run_id}:{parent_step_key}"' in src

    def test_complete_clears_slot(self) -> None:
        """**``complete()`` 必须把 ``active_parent_slot`` 置 NULL**。

        忘了清 → 该父步骤**永远**无法再次调用（唯一键一直被占用），
        而这不会抛任何异常，是纯静默故障。
        """
        src = inspect.getsource(ProviderCallRepository.complete)
        assert '"active_parent_slot": None' in src
        assert "释放槽位" in src

    def test_slot_conflict_prechecked(self) -> None:
        """撞 ``uk_active_parent`` 前要先查一次，给出可读错误。

        直接把 1062 抛给上层，用户只看到「Duplicate entry」，
        不知道是「上一次调用还没结束」。
        """
        src = inspect.getsource(ProviderCallRepository.create)
        assert "CALL_SLOT_OCCUPIED" in src
        assert "active_parent_slot = :slot" in src
        assert "已有活跃调用" in src

    def test_slot_check_does_not_auto_clear(self) -> None:
        """**不能自动清理过期槽位**。

        自动清会和「真正在跑的长调用」抢槽位——一个跑了 130 秒的调用
        若 deadline 是 120 秒，会被误判为残留而清掉，
        然后第二个调用起来，双倍计费。
        """
        src = inspect.getsource(ProviderCallRepository.create)
        # 槽位检查分支里不允许出现 UPDATE
        slot_block = src[src.index("occupant = (") : src.index("await session.execute(\n            text(\n                \"\"\"\n                INSERT INTO ai_provider_call")]
        assert "UPDATE" not in slot_block
        assert "DELETE" not in slot_block

    def test_logical_key_reuse_before_slot_check(self) -> None:
        """顺序必须是「先查 logical_call_key，再查槽位」。

        反过来：同一逻辑调用的重试会被自己的槽位挡住——
        重试永远不可能成功。
        """
        src = inspect.getsource(ProviderCallRepository.create)
        assert src.index("logical_call_key = :lkey") < src.index("active_parent_slot = :slot")


# ---------------------------------------------------------------------------
# 双重幂等键
# ---------------------------------------------------------------------------


class TestDualIdempotency:
    def test_logical_key_unique_includes_service_and_run(self) -> None:
        """``(tenant, caller_service, parent_run_id, logical_call_key)``。

        漏 caller_service → production 和 insight 用同一个 key 会互撞。
        """
        src = inspect.getsource(ProviderCallRepository.create)
        assert "caller_service = :svc" in src
        assert "parent_run_id = :prid" in src
        assert "logical_call_key = :lkey" in src

    def test_reuse_returns_same_call_id(self) -> None:
        src = inspect.getsource(ProviderCallRepository.create)
        assert '"reused": True' in src
        assert 'existing["call_id"]' in src

    def test_cost_entry_checks_command_id_first(self) -> None:
        """服务侧幂等优先于平台侧——本地命令重复不必问平台。"""
        src = inspect.getsource(CostEntryRepository.record)
        assert src.index("command_id = :cmd") < src.index(
            "provider_charge_key = :ck"
        )

    def test_provider_charge_key_required(self) -> None:
        """**``provider_charge_key`` 是平台费用唯一标识，不能为空**。

        允许为空 → 两条 NULL/'' 不算重复 → 账单重复入账 → 预算被多扣。
        """
        src = inspect.getsource(CostEntryRepository.record)
        assert "provider_charge_key 不能为空" in src

    def test_duplicate_reason_distinguished(self) -> None:
        """两个来源要能区分，便于排障与对账。"""
        src = inspect.getsource(CostEntryRepository.record)
        assert '"reason": "command_id"' in src
        assert '"reason": "provider_charge_key"' in src


# ---------------------------------------------------------------------------
# 金额精度
# ---------------------------------------------------------------------------


class TestMoneyPrecision:
    def test_six_decimals_accepted(self) -> None:
        assert _money(Decimal("1.123456"), field="x") == Decimal("1.123456")

    def test_seven_decimals_rejected(self) -> None:
        """``DECIMAL(18,6)`` 第 7 位会被 MySQL 静默四舍五入——
        必须在应用层拒绝，否则对账时差额永远查不出来。"""
        with pytest.raises(ValidationError, match="6 位小数"):
            _money(Decimal("1.1234567"), field="x")

    def test_negative_rejected(self) -> None:
        with pytest.raises(ValidationError, match="不能为负"):
            _money(Decimal("-1"), field="x")

    def test_cost_entry_allows_negative_delta(self) -> None:
        """**费用分录的 ``amount_delta`` 允许负数**（退款/调整）。

        用增量记账而非覆盖，任何时刻余额都能由分录累加复算，可审计。
        """
        src = inspect.getsource(CostEntryRepository.record)
        assert "amount_delta.quantize(Decimal(\"0.000001\"))" in src
        # 不允许走 _money（它拒负数）
        assert "_money(amount_delta" not in src


class TestCurrency:
    @pytest.mark.parametrize("raw", ["cny", "Cny", " CNY "])
    def test_uppercased(self, raw: str) -> None:
        assert _currency(raw) == "CNY"

    @pytest.mark.parametrize("raw", ["RMB1", "CN", "CNYY", ""])
    def test_invalid_rejected(self, raw: str) -> None:
        with pytest.raises(ValidationError, match="ISO 4217"):
            _currency(raw)


# ---------------------------------------------------------------------------
# 目录作用域
# ---------------------------------------------------------------------------


class TestCatalogScope:
    """``scope_key`` 格式：``platform`` 或 ``tenant:<id>``（`26` §48）。

    **这是本轮修正的一个真实缺陷**：初版写成 ``global`` / 裸租户 id，
    与 `26` DBT-058~064 的原文口径不符。按错值写库后，
    按 ``scope_key`` 精确查询平台预置目录会全部查空。
    """

    def test_tenant_scope(self) -> None:
        sc = _catalog_scope("tnt_1")
        assert sc == CatalogScope("tenant", "tnt_1", "tenant:tnt_1")

    def test_platform_scope(self) -> None:
        sc = _catalog_scope(None)
        assert sc == CatalogScope("global", None, "platform")

    def test_platform_key_is_platform_not_global(self) -> None:
        """**``PLATFORM_SCOPE_KEY`` 必须是 ``platform``**。

        文档原文多处写 ``platform``；误写成 ``global`` 会让所有
        「取平台默认」的查询落空，而这是静默失败——查不到就走
        「没有默认」分支，调用方拿到 None 却不知道是格式错了。
        """
        assert PLATFORM_SCOPE_KEY == "platform"
        assert PLATFORM_SCOPE_KEY != "global"

    def test_tenant_prefix(self) -> None:
        assert TENANT_SCOPE_PREFIX == "tenant:"
        assert tenant_scope_key("tnt_1") == "tenant:tnt_1"

    def test_tenant_and_platform_namespaces_disjoint(self) -> None:
        """带前缀是为了命名空间不相交。

        裸 id 时，若某租户 id 恰好是 ``platform``，就会与平台目录撞车。
        """
        assert not tenant_scope_key("platform").startswith(PLATFORM_SCOPE_KEY)
        assert tenant_scope_key("platform") == "tenant:platform"

    def test_blank_tenant_rejected(self) -> None:
        """空白租户 id 会退化成 ``scope_key="tenant:   "``，是脏数据。"""
        with pytest.raises(ValidationError, match="空白"):
            _catalog_scope("   ")

    def test_reserved_platform_tenant_id_rejected(self) -> None:
        """租户 id 不能是 ``platform``——会和平台目录保留键冲突。"""
        with pytest.raises(ValidationError, match="platform"):
            _catalog_scope("platform")

    def test_tenant_resolve_prioritizes_tenant_over_platform(self) -> None:
        """租户自定义优先于平台——否则租户改了价格却不生效。"""
        src = inspect.getsource(ModelVersionRepository.resolve)
        assert "tenant_scope_key(tid)" in src
        assert "PLATFORM_SCOPE_KEY" in src

    def test_prompt_and_workflow_same_priority(self) -> None:
        for repo in (PromptVersionRepository, WorkflowDefinitionRepository):
            src = inspect.getsource(repo.resolve)
            assert "tenant_scope_key(tid)" in src, repo.__name__
            assert "PLATFORM_SCOPE_KEY" in src, repo.__name__

    def test_provider_account_same_priority(self) -> None:
        src = inspect.getsource(ProviderAccountRepository.find)
        assert "tenant_scope_key(tid)" in src
        assert "PLATFORM_SCOPE_KEY" in src
        # 不许再出现写死的 'global'
        assert "scope_key = 'global'" not in src


# ---------------------------------------------------------------------------
# 凭据安全
# ---------------------------------------------------------------------------


class TestCredentialSafety:
    def test_plaintext_credential_rejected(self) -> None:
        """``credential_ref`` 必须是引用（``sm://``），**不是明文密钥**。

        这个校验是在写库前拦截；漏了就会把密钥写进数据库+备份+日志。
        """
        src = inspect.getsource(ProviderAccountRepository.create)
        assert '"://" not in credential_ref' in src
        assert "不能是明文" in src

    def test_all_refs_required(self) -> None:
        src = inspect.getsource(ProviderAccountRepository.create)
        for f in ("display_name", "credential_ref", "callback_verifier_ref", "key_id"):
            assert f in src, f"缺 {f} 校验"

    def test_no_secret_column_written(self) -> None:
        """表里根本没有明文密钥列——只允许 ``*_ref``。"""
        src = AI_FILE.read_text(encoding="utf-8")
        assert "api_key" not in src.lower().replace("api_key_ref", "")
        assert "secret_key" not in src.lower()


class TestPricingIntegrity:
    def test_empty_pricing_rejected(self) -> None:
        """没有价格就无法计费，允许空定价会让成本算成 0。"""
        src = inspect.getsource(ModelVersionRepository.create)
        assert "没有价格无法计费" in src

    def test_price_goes_with_version(self) -> None:
        """价格在版本里，换价必须发新 version_tag。

        改旧版本价格会让历史调用无法复算——当时按什么价扣的钱永久丢失。
        """
        src = inspect.getsource(ModelVersionRepository.create)
        assert "version_tag" in src
        assert "换价" in src or "调价" in src


# ---------------------------------------------------------------------------
# 枚举与常量
# ---------------------------------------------------------------------------


class TestEnums:
    def test_call_status(self) -> None:
        assert CALL_STATUS == {
            "pending", "running", "succeeded", "failed", "timeout", "cancelled",
        }

    def test_cost_status(self) -> None:
        assert COST_STATUS == {"pending", "estimated", "settled", "disputed"}

    def test_entry_kinds(self) -> None:
        assert ENTRY_KINDS == {
            "reserve", "settle", "refund", "adjust", "provider_charge",
        }

    def test_access_scopes(self) -> None:
        assert ACCESS_SCOPES == {"tenant", "workspace", "private"}

    def test_mock_provider_present(self) -> None:
        """测试与本地开发依赖 ``mock`` 供应商。"""
        assert "mock" in PROVIDER_CODES

    def test_complete_rejects_non_terminal(self) -> None:
        """``complete`` 只能用于终态——传 running 会绕开状态机。"""
        src = inspect.getsource(ProviderCallRepository.complete)
        assert 'status in {"pending", "running"}' in src
        assert "只能用于终态" in src

    def test_complete_requires_running_source(self) -> None:
        """源状态必须是 pending/running，防重复完成。"""
        src = inspect.getsource(ProviderCallRepository.complete)
        assert "status IN ('pending', 'running')" in src


# ---------------------------------------------------------------------------
# 表名 / 列名陷阱
# ---------------------------------------------------------------------------


class TestSqlQuoting:
    """``usage`` 是 MySQL 保留字——**踩过两次**。"""

    def test_insert_quotes_usage(self) -> None:
        src = inspect.getsource(ProviderCallRepository.create)
        assert "`usage`" in src

    def test_select_quotes_usage(self) -> None:
        src = inspect.getsource(ProviderCallRepository.get)
        assert "`usage`" in src

    def test_cas_update_quotes_usage(self) -> None:
        """``complete()`` 走 CasSpec，assignments 的 key 也要反引号。"""
        src = inspect.getsource(ProviderCallRepository.complete)
        assert 'assignments["`usage`"]' in src


class TestJsonHelpers:
    def test_datetime_serializable(self) -> None:
        """快照里常有 datetime，``json.dumps`` 默认会 TypeError。"""
        from datetime import UTC, datetime

        out = _j({"at": datetime(2026, 12, 11, tzinfo=UTC)})
        assert "2026-12-11" in out

    def test_keys_sorted(self) -> None:
        """排序保证同一 dict 不同插入顺序产出同一 hash。"""
        assert _j({"b": 1, "a": 2}) == '{"a": 2, "b": 1}'

    def test_no_ascii_escape(self) -> None:
        assert "文案" in _j({"k": "文案"})


# ---------------------------------------------------------------------------
# 错误类型归属
# ---------------------------------------------------------------------------


class TestErrorMapping:
    def test_insufficient_budget_is_conflict_code(self) -> None:
        """``InsufficientBudgetError`` 归 ``E0005 CONFLICT``。

        不用 ``E0011 POLICY_NOT_CONFIGURED``——策略**已**配置，只是钱不够。
        """
        from sparkrise.common.contracts.errors import ErrorCode

        assert InsufficientBudgetError.code is ErrorCode.CONFLICT

    def test_reason_codes_exist(self) -> None:
        from sparkrise.common.contracts.errors import ReasonCode

        assert ReasonCode.BUDGET_EXCEEDED == "BUDGET_EXCEEDED"
        assert ReasonCode.CALL_SLOT_OCCUPIED == "CALL_SLOT_OCCUPIED"
        assert ReasonCode.CHARGE_ALREADY_RECORDED == "CHARGE_ALREADY_RECORDED"

    def test_slot_conflict_uses_dedicated_reason(self) -> None:
        src = inspect.getsource(ProviderCallRepository.create)
        assert "ReasonCode.CALL_SLOT_OCCUPIED" in src


# ---------------------------------------------------------------------------
# 提示词版本
# ---------------------------------------------------------------------------


class TestPromptVersion:
    def test_hash_computed_server_side(self) -> None:
        """**``template_hash`` 必须由服务端从原文计算**。

        允许调用方传 hash → 传个对不上的值就能让篡改无法被发现，
        整条「可复现」链断掉。
        """
        src = inspect.getsource(PromptVersionRepository.create)
        assert "hashlib.sha256(normalized.encode" in src
        # 签名里不允许出现 template_hash 入参
        import inspect as _i

        sig = _i.signature(PromptVersionRepository.create)
        assert "template_hash" not in sig.parameters

    def test_newline_normalized_before_hash(self) -> None:
        """hash 前必须统一换行。

        Windows 编辑器保存一次就变成 CRLF，若不规范化，
        同一份模板会算出两个 hash，``verify_template`` 永远失败。
        """
        src = inspect.getsource(PromptVersionRepository.create)
        assert '.replace("\\r\\n", "\\n")' in src
        assert '.replace("\\r", "\\n")' in src

    def test_verify_template_exists(self) -> None:
        """必须能校验「当前模板原文仍是登记的那份」。

        缺这个方法，对象存储里的模板被误覆盖后，同一
        ``prompt_version_id`` 会跑出两种结果，且无人察觉。
        """
        assert hasattr(PromptVersionRepository, "verify_template")
        src = inspect.getsource(PromptVersionRepository.verify_template)
        assert "expected" in src and "actual" in src

    def test_template_ref_must_be_uri(self) -> None:
        """``template_ref`` 必须是受审引用，不能是裸字面量。"""
        src = inspect.getsource(PromptVersionRepository.create)
        assert '"://" not in template_ref' in src

    def test_output_schema_required(self) -> None:
        """结构化输出必须声明 schema——否则无法校验模型返回。"""
        src = inspect.getsource(PromptVersionRepository.create)
        assert "output_schema_ref 不能为空" in src

    def test_version_required(self) -> None:
        """模板不可变：改内容必须发新 version_tag。"""
        src = inspect.getsource(PromptVersionRepository.create)
        assert "改模板必须发新版本" in src

    def test_publish_only_from_draft(self) -> None:
        """``publish`` 只能从 draft 出发。

        对 retired 的 publish 会让历史接口静默复活。
        """
        src = inspect.getsource(PromptVersionRepository.publish)
        assert "status = 'draft'" in src
        # ``revision = revision + 1`` 由 CasSpec.build() 强制注入，
        # 不在方法源码里——所以断言「走了 cas_update」而不是字面 SQL。
        assert "cas_update(" in src

    def test_status_values(self) -> None:
        assert PROMPT_STATUS == {"draft", "active", "retired", "disabled"}


# ---------------------------------------------------------------------------
# 工作流版本
# ---------------------------------------------------------------------------


class TestWorkflowDefinition:
    def test_resume_format_whitelist(self) -> None:
        """**只允许 ``pipeline-resume.v1``**。

        `26` DBT-064 明确「不使用 Redis Graph 或第三方图检查点」。
        放开白名单等于让实现偷偷换成 Graph 检查点。
        """
        assert RESUME_FORMATS == {"pipeline-resume.v1"}
        src = inspect.getsource(WorkflowDefinitionRepository.create)
        assert "resume_format not in RESUME_FORMATS" in src

    def test_check_resumable_rejects_mismatch(self) -> None:
        """格式不匹配必须**拒绝恢复**而不是硬解析。

        硬解析会把旧检查点的字段错位映射成错误状态，
        比直接失败危险得多。
        """
        src = inspect.getsource(WorkflowDefinitionRepository.check_resumable)
        assert 'row["resume_format"] == resume_format' in src
        assert '"registered"' in src and '"requested"' in src

    def test_pipeline_hash_server_side(self) -> None:
        src = inspect.getsource(WorkflowDefinitionRepository.create)
        assert "hashlib.sha256(normalized.encode" in src
        import inspect as _i

        sig = _i.signature(WorkflowDefinitionRepository.create)
        assert "pipeline_hash" not in sig.parameters

    def test_state_schema_version_required(self) -> None:
        """显式记录步骤 IO schema 版本，恢复时才能判断兼容性。"""
        src = inspect.getsource(WorkflowDefinitionRepository.create)
        assert "state_schema_version 不能为空" in src

    def test_status_values(self) -> None:
        assert WORKFLOW_STATUS == {"draft", "active", "retired", "disabled"}

    def test_default_is_draft(self) -> None:
        import inspect as _i

        sig = _i.signature(WorkflowDefinitionRepository.create)
        assert sig.parameters["status"].default == "draft"


# ---------------------------------------------------------------------------
# 供应商回调
# ---------------------------------------------------------------------------


class TestProviderCallback:
    """回调是越权的经典入口——本轮最需要盯紧的一块。"""

    def test_dedup_key_is_provider_event_id(self) -> None:
        """``uk (provider_code, provider_account_ref, provider_event_id)``。

        用回调自报的 ``callback_id`` 或时间戳去重都不行——
        平台重推时这两个都会变，只有 ``provider_event_id`` 稳定。
        """
        src = inspect.getsource(ProviderCallbackRepository.receive)
        assert "provider_event_id = :peid" in src
        assert "provider_account_ref = :pref" in src
        assert "provider_code = :pcode" in src

    def test_duplicate_returns_existing(self) -> None:
        src = inspect.getsource(ProviderCallbackRepository.receive)
        assert '"duplicate": True' in src
        assert 'existing["callback_id"]' in src

    def test_tenant_nullable_for_orphan(self) -> None:
        """孤儿回调的 ``tenant_id`` 必须是 NULL。

        **绝不能按回调自报的 tenant 写入**——那是越权的经典入口。
        """
        src = inspect.getsource(ProviderCallbackRepository.receive)
        assert '"t": tenant_id' in src
        # tenant_id 参数默认 None
        import inspect as _i

        sig = _i.signature(ProviderCallbackRepository.receive)
        assert sig.parameters["tenant_id"].default is None
        assert sig.parameters["call_id"].default is None

    def test_poll_cannot_masquerade_as_signature(self) -> None:
        """``authenticated_poll`` 不许带 ``signature_verified=1``。

        把未验签回调标成轮询，等于绕过验签直接改业务状态。
        """
        src = inspect.getsource(ProviderCallbackRepository.receive)
        assert "authenticated_poll 不应有 signature_verified" in src

    def test_signature_requires_flag(self) -> None:
        """``verification_method=signature`` 时 verified 必须有 signature_verified 支撑。"""
        src = inspect.getsource(ProviderCallbackRepository.receive)
        assert "verified 必须伴随 signature_verified" in src

    def test_bind_call_fills_tenant(self) -> None:
        """关联时同时补 ``tenant_id``——只能从 call 读，不能抄回调体。"""
        src = inspect.getsource(ProviderCallbackRepository.bind_call)
        assert '"tenant_id": tenant_id' in src
        assert "tenant_id 必须从 ai_provider_call 读取后传入" in src
        assert "call_id IS NULL" in src

    def test_apply_requires_verified(self) -> None:
        """**``verified = 1`` 是应用的硬条件**。

        未验签回调一旦能改业务状态，整个验签机制就是摆设。
        """
        src = inspect.getsource(ProviderCallbackRepository.mark_applied)
        assert '"verified = 1"' in src
        assert "status = 'bound'" in src

    def test_apply_requires_bound(self) -> None:
        src = inspect.getsource(ProviderCallbackRepository.mark_applied)
        assert "status = 'bound'" in src

    def test_list_orphans(self) -> None:
        """回调先于调用到达时必须能捞出来补关联。"""
        src = inspect.getsource(ProviderCallbackRepository.list_orphans)
        assert "call_id IS NULL" in src
        assert "ORDER BY received_at" in src

    def test_callback_status_values(self) -> None:
        assert CALLBACK_STATUS == {"received", "bound", "applied", "ignored", "rejected"}

    def test_verification_methods(self) -> None:
        assert VERIFICATION_METHODS == {"signature", "authenticated_poll"}

    def test_default_status_is_received(self) -> None:
        """新建回调落 ``received``，不是直接 ``applied``。"""
        src = inspect.getsource(ProviderCallbackRepository.receive)
        assert "'received'" in src


class TestVersionStateEnumConsistency:
    def test_model_status_matches_prompt(self) -> None:
        """模型/提示词/工作流三类版本状态集合必须一致。

        不一致会让同一个「发布」动作在不同目录类型上表现不同。
        """
        assert MODEL_STATUS == PROMPT_STATUS == WORKFLOW_STATUS


# ---------------------------------------------------------------------------
# 周期滚动与结转
# ---------------------------------------------------------------------------


class TestPeriodBounds:
    """周期边界必须是**自然月对齐的半开区间**。"""

    def test_month_start(self) -> None:
        from datetime import UTC, datetime

        from sparkrise.modules.ai.infrastructure.persistence.repositories import (
            period_bounds,
        )

        s, e = period_bounds(datetime(2026, 12, 11, 5, 30, tzinfo=UTC))
        assert s == datetime(2026, 12, 1, tzinfo=UTC)
        assert e == datetime(2027, 1, 1, tzinfo=UTC)

    def test_month_year_rollover(self) -> None:
        """12 月的 end 必须落到**次年** 1 月，不能是 ``month+1 = 13``。"""
        from datetime import UTC, datetime

        from sparkrise.modules.ai.infrastructure.persistence.repositories import (
            period_bounds,
        )

        _, e = period_bounds(datetime(2026, 12, 31, 23, 59, 59, tzinfo=UTC))
        assert e.year == 2027 and e.month == 1

    def test_quarter(self) -> None:
        from datetime import UTC, datetime

        from sparkrise.modules.ai.infrastructure.persistence.repositories import (
            period_bounds,
        )

        s, e = period_bounds(datetime(2026, 11, 1, tzinfo=UTC), granularity="quarter")
        assert (s.month, e.month) == (10, 1)

    def test_quarter_q4_rollover(self) -> None:
        from datetime import UTC, datetime

        from sparkrise.modules.ai.infrastructure.persistence.repositories import (
            period_bounds,
        )

        _, e = period_bounds(datetime(2026, 12, 1, tzinfo=UTC), granularity="quarter")
        assert (e.year, e.month) == (2027, 1)

    def test_year(self) -> None:
        from datetime import UTC, datetime

        from sparkrise.modules.ai.infrastructure.persistence.repositories import (
            period_bounds,
        )

        s, e = period_bounds(datetime(2026, 6, 1, tzinfo=UTC), granularity="year")
        assert (s.month, e.month) == (1, 1)

    def test_half_open_adjacent_no_overlap_no_gap(self) -> None:
        """**相邻两个月不重叠也不留空洞**。

        闭区间时上月末 23:59:59.999999 与下月初 00:00:00 之间
        是否需要减 1 微秒，任何一处写错都是重叠或空洞。
        半开区间 ``[start, end)`` 天然无缝。
        """
        from datetime import UTC, datetime

        from sparkrise.modules.ai.infrastructure.persistence.repositories import (
            period_bounds,
        )

        _, dec_end = period_bounds(datetime(2026, 12, 1, tzinfo=UTC))
        jan_start, _ = period_bounds(datetime(2027, 1, 1, tzinfo=UTC))
        assert dec_end == jan_start

    def test_naive_datetime_rejected(self) -> None:
        """无时区的时间无法确定周期归属。"""
        from datetime import datetime

        from sparkrise.modules.ai.infrastructure.persistence.repositories import (
            period_bounds,
        )

        with pytest.raises(ValidationError, match="时区"):
            period_bounds(datetime(2026, 12, 1))

    def test_invalid_granularity(self) -> None:
        from datetime import UTC, datetime

        from sparkrise.modules.ai.infrastructure.persistence.repositories import (
            period_bounds,
        )

        with pytest.raises(ValidationError, match="granularity"):
            period_bounds(datetime(2026, 12, 1, tzinfo=UTC), granularity="week")


class TestPeriodOverlapCheck:
    """**周期不可重叠**（`26` DBT-056 本表规则）。"""

    def test_overlap_query_uses_half_open_logic(self) -> None:
        """重叠判定必须写成 ``a.start < b.end AND a.end > b.start``。

        写成 ``a.start <= b.end AND a.end >= b.start`` 会把
        「首尾相接」误判成重叠——相邻两个月的账户就建不出来。
        """
        src = inspect.getsource(BudgetAccountRepository.get_or_create)
        assert "period_start < :pe AND period_end > :ps" in src
        # 不许出现 <= / >=
        assert "period_start <= :pe" not in src
        assert "period_end >= :ps" not in src

    def test_overlap_excludes_same_start(self) -> None:
        """起点相同是「同一个账户」，走复用分支，不算冲突。"""
        src = inspect.getsource(BudgetAccountRepository.get_or_create)
        assert "period_start <> :ps" in src

    def test_overlap_raises(self) -> None:
        src = inspect.getsource(BudgetAccountRepository.get_or_create)
        assert "预算周期与已有账户重叠" in src


class TestRollPeriod:
    def test_uses_given_time_not_now(self) -> None:
        """**必须按传入的 ``at`` 算周期**，不能用 ``datetime.now()``。

        对账/补账要能指定历史时点。写死 now 会把上月补记落到本月账户，
        两个周期的账混在一起。
        """
        src = inspect.getsource(BudgetAccountRepository.roll_period)
        assert "period_bounds(at, granularity=granularity)" in src
        # 计算周期时不许用 now。用 AST 剔除 docstring 取真实代码，
        # 否则文档里提到 ``datetime.now()`` 会造成误判。
        import ast
        import textwrap

        tree = ast.parse(textwrap.dedent(src))
        fn = tree.body[0]
        body = fn.body[1:] if (
            fn.body
            and isinstance(fn.body[0], ast.Expr)
            and isinstance(fn.body[0].value, ast.Constant)
            and isinstance(fn.body[0].value.value, str)
        ) else fn.body
        code_only = "\n".join(ast.unparse(n) for n in body)
        calc_code = code_only.split("self.get_or_create(")[0]
        assert "datetime.now()" not in calc_code, calc_code

    def test_default_does_not_close_previous(self) -> None:
        """默认不关旧户。

        旧户可能还有未结算冻结（``reserved > 0``），关掉会让
        后续补差记账被 ``status = 'active'`` 拦住。
        """
        sig = inspect.signature(BudgetAccountRepository.roll_period)
        assert sig.parameters["close_previous"].default is False

    def test_close_only_when_no_reserved(self) -> None:
        """即使显式要求关户，也必须 ``reserved_amount = 0``。"""
        src = inspect.getsource(BudgetAccountRepository.roll_period)
        assert "AND reserved_amount = 0" in src

    def test_close_only_earlier_periods(self) -> None:
        src = inspect.getsource(BudgetAccountRepository.roll_period)
        assert "period_end <= :ps" in src


class TestCarryOver:
    def test_default_mode_is_unused(self) -> None:
        """默认结转**未用额度**（limit - spent - reserved），不含冻结。"""
        sig = inspect.signature(BudgetAccountRepository.carry_over)
        assert sig.parameters["mode"].default == "unused"

    def test_remaining_limit_requires_no_reserved(self) -> None:
        """``remaining_limit`` 必须要求旧户无在途冻结。

        否则把「已冻结给在途调用的钱」也结转过去，
        同一笔钱被算两遍，可用额度凭空翻倍。
        """
        src = inspect.getsource(BudgetAccountRepository.carry_over)
        assert 'if mode == "remaining_limit" and src.reserved_amount > 0:' in src
        assert "会把同一笔钱算两遍" in src

    def test_cross_currency_rejected(self) -> None:
        """不同币种不能直接相加。"""
        src = inspect.getsource(BudgetAccountRepository.carry_over)
        assert "src.currency != dst.currency" in src

    def test_carry_increases_limit_not_negative_spend(self) -> None:
        """结转抬高新户 ``limit_amount``，**不伪造负数 spent**。

        负数 spent 会让账本失去「非负」性质，对账时无法区分
        「结转进来」和「退款入账」。
        """
        src = inspect.getsource(BudgetAccountRepository.carry_over)
        assert "limit_amount = limit_amount + :amt" in src
        assert "spent_amount = spent_amount -" not in src

    def test_zero_carry_returns_early(self) -> None:
        src = inspect.getsource(BudgetAccountRepository.carry_over)
        assert 'if amount <= 0:' in src

    def test_modes(self) -> None:
        from sparkrise.modules.ai.infrastructure.persistence.repositories import (
            CARRY_OVER_MODES,
        )

        assert CARRY_OVER_MODES == {"unused", "remaining_limit"}


class TestStatusSnapshot:
    def test_exhausted_is_derived(self) -> None:
        """``exhausted`` 是**派生字段**，不是 status。"""
        src = inspect.getsource(BudgetAccountRepository.status_snapshot)
        assert '"exhausted": spent >= limit' in src

    def test_available_computed(self) -> None:
        src = inspect.getsource(BudgetAccountRepository.status_snapshot)
        assert "limit - spent - reserved" in src

    def test_ordered_by_period_desc(self) -> None:
        src = inspect.getsource(BudgetAccountRepository.status_snapshot)
        assert "ORDER BY period_start DESC" in src


class TestGranularity:
    def test_values(self) -> None:
        from sparkrise.modules.ai.infrastructure.persistence.repositories import (
            PERIOD_GRANULARITIES,
        )

        assert PERIOD_GRANULARITIES == {"month", "quarter", "year"}

    def test_no_weekly(self) -> None:
        """不提供周粒度：周跨月会让「不可重叠」校验与月度财务严重错位。"""
        from sparkrise.modules.ai.infrastructure.persistence.repositories import (
            PERIOD_GRANULARITIES,
        )

        assert "week" not in PERIOD_GRANULARITIES
