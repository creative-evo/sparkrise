"""E50000 错误分类（T-MKT04）：白名单为空时全部 unknown，保守停发核对。"""

from __future__ import annotations

import pytest

from sparkrise.modules.insight.infrastructure.adapters.market.providers.chanmama import (
    error_classifier as ec,
)


class TestE50000ConservativeDefault:
    def test_no_result_whitelist_is_empty_by_default(self) -> None:
        assert ec.NO_RESULT_WHITELIST == ()

    @pytest.mark.parametrize(
        ("api", "msg", "shape"),
        [
            ("video_detail_info", "查询无结果", "list"),
            ("video_library_custom_search_video", "无匹配数据", "list"),
            ("extract_video_copywriting", "系统错误", "dict"),
            ("video_storyboard", "处理最后结果超时", "dict"),
            ("video_search", "", "other"),
        ],
    )
    def test_all_50000_are_unknown_until_whitelisted(self, api: str, msg: str, shape: str) -> None:
        assert ec.classify_response(api=api, envelope_code=50000, msg=msg, business_shape=shape) == "unknown"

    def test_whitelisted_50000_can_be_no_result(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(
            ec, "NO_RESULT_WHITELIST", (("video_library_custom_search_video", "无匹配数据", "list"),)
        )
        assert (
            ec.classify_response(
                api="video_library_custom_search_video",
                envelope_code=50000,
                msg="无匹配数据",
                business_shape="list",
            )
            == "no_result_confirmed"
        )
        # 同 code 同 msg 但业务体形状不符 → 仍 unknown
        assert (
            ec.classify_response(
                api="video_library_custom_search_video",
                envelope_code=50000,
                msg="无匹配数据",
                business_shape="dict",
            )
            == "unknown"
        )


class TestOtherClassifications:
    def test_ok_code_zero(self) -> None:
        assert ec.classify_response(api="x", envelope_code=0, msg="success", business_shape="list") == "ok"

    def test_permission_codes(self) -> None:
        assert ec.classify_response(api="x", envelope_code=52000, msg="", business_shape="dict") == "permission"
        assert ec.classify_response(api="x", envelope_code=1, msg="", http_status=401) == "permission"
        assert ec.classify_response(api="x", envelope_code=1, msg="", http_status=403) == "permission"
        assert ec.classify_response(api="x", envelope_code=-1, msg="无权限", business_shape="dict") == "permission"

    def test_param_error_code_minus_one(self) -> None:
        assert ec.classify_response(api="x", envelope_code=-1, msg="参数缺失", business_shape="dict") == "param_error"

    def test_timeout_flag_and_rate_limit(self) -> None:
        assert ec.classify_response(api="x", envelope_code=None, msg="", timed_out=True) == "timeout"
        assert ec.classify_response(api="x", envelope_code=1, msg="", http_status=429) == "rate_limit"
        assert ec.classify_response(api="x", envelope_code=1, msg="请求过于频繁", business_shape="dict") == "rate_limit"

    def test_credits_and_malformed(self) -> None:
        assert ec.classify_response(api="x", envelope_code=1, msg="积分不足", business_shape="dict") == "credits_exhausted"
        assert ec.classify_response(api="x", envelope_code=None, msg="", malformed=True) == "malformed"

    def test_unknown_fallback_and_unclassified_timeout_text(self) -> None:
        assert ec.classify_response(api="x", envelope_code=1, msg="莫名其妙", business_shape="dict") == "unknown"
        # 5xx msg 含超时 → 仍归 unknown（结果未知，不在本层自动重试）
        assert ec.classify_response(api="x", envelope_code=1, msg="处理超时", business_shape="dict") == "unknown"

    def test_outcome_sets(self) -> None:
        assert "unknown" in ec.UNKNOWN_OUTCOMES and "timeout" in ec.UNKNOWN_OUTCOMES
        assert "param_error" in ec.DEFINITE_FAILURE_OUTCOMES
        assert "unknown" not in ec.DEFINITE_FAILURE_OUTCOMES
