"""``seed_model_catalog`` 的纯函数判定（不连库）。

## 为什么值得单独测

这个脚本要往两张表写数据，而**它写错了不会报错，只会让 AS-21 恒返回空列表**——
那看起来和「还没配」一模一样，谁也不会发现种错了。所以把三处最容易出错、
又完全不需要数据库的判定固化成断言：

1. **示例特征**：``display_name`` 不带「示例」就会被当成真实模型目录出现在客户界面上
2. **幂等比对**：只看语义字段（``display_name``/``status``/``enabled``/``is_default``），
   不看时间戳与 ``revision``
3. **唯一键命中但主键不同**（本脚本第一次实现的真实故障）：``uk`` 相同意味着
   「这一行存在」，但策略行指着的 ``model_version_id`` 与目录行实际主键可能不同，
   两边对不上就交集恒空。把它判成「幂等跳过」比直接失败更危险

DB 行为（插行、upsert、purge）由 CLI 端到端验证，不在这里用 sqlite 复刻一遍。
"""

from __future__ import annotations

from argparse import Namespace

from tools.bootstrap.seed_model_catalog import (
    EXAMPLE_ADAPTER_KEY,
    EXAMPLE_ID_PREFIX,
    SeedSpec,
    _model_diff,
    _policy_diff,
    _spec_from_args,
    _validate_example_values,
    validate_spec,
)


def _spec(**over: object) -> SeedSpec:
    base = dict(
        tenant_id="tnt_1",
        stage="production",
        model_version_id=f"{EXAMPLE_ID_PREFIX}production_v1",
        display_name="示例模型（production）",
        enabled=True,
        is_default=False,
        library_id=None,
    )
    base.update(over)
    return SeedSpec(**base)  # type: ignore[arg-type]


class TestValidateSpec:
    def test_good_spec_passes(self) -> None:
        assert validate_spec(_spec()) == []

    def test_display_name_must_look_like_example(self) -> None:
        """不带「示例」= 会被当成真实模型目录。"""
        problems = validate_spec(_spec(display_name="GPT-5 Turbo"))
        assert any("示例" in p for p in problems)

    def test_model_version_id_must_carry_prefix(self) -> None:
        """没有前缀 purge 认不出它，也容易与真实目录撞名。"""
        problems = validate_spec(_spec(model_version_id="mver_real_model"))
        assert any(EXAMPLE_ID_PREFIX in p for p in problems)

    def test_stage_follows_ddl_limit(self) -> None:
        assert any("32" in p for p in validate_spec(_spec(stage="x" * 33)))

    def test_empty_tenant_is_rejected(self) -> None:
        assert any("tenant" in p for p in validate_spec(_spec(tenant_id="  ")))


class TestExampleValues:
    def test_whitelisted_provider_and_currency(self) -> None:
        """``provider_code`` 必须在 AI 域白名单里，否则等于绕过仓储的校验。"""
        assert _validate_example_values() == []


class TestModelDiff:
    def test_missing(self) -> None:
        assert _model_diff(None, _spec()) == "missing"

    def test_same_row_is_idempotent(self) -> None:
        row = {
            "model_version_id": f"{EXAMPLE_ID_PREFIX}production_v1",
            "display_name": "示例模型（production）",
            "status": "active",
            "scope_key": "tenant:tnt_1",
        }
        assert _model_diff(row, _spec()) is None

    def test_uk_hit_with_other_pk_is_conflict(self) -> None:
        """**本脚本第一次实现的真实故障**：uk 命中但主键不同 → 交集恒空。

        ``ModelVersionRepository.create`` 不接受调用方指定 id，用它种出来的行
        主键是随机的（``mver_f59a…``），而策略行写的是 ``mver_example_…``。
        若这里判成「幂等跳过」，CLI 会报成功、AS-21 仍然空列表。
        """
        row = {
            "model_version_id": "mver_f59a41afdf80a199371f604a",
            "display_name": "示例模型（production）",
            "status": "active",
            "scope_key": "tenant:tnt_1",
        }
        diff = _model_diff(row, _spec())
        assert diff is not None
        assert "mver_f59a41afdf80a199371f604a" in diff

    def test_display_name_change_is_reported(self) -> None:
        row = {
            "model_version_id": f"{EXAMPLE_ID_PREFIX}production_v1",
            "display_name": "另一个名字",
            "status": "active",
            "scope_key": "tenant:tnt_1",
        }
        assert "display_name" in (_model_diff(row, _spec()) or "")

    def test_inactive_status_is_reported(self) -> None:
        row = {
            "model_version_id": f"{EXAMPLE_ID_PREFIX}production_v1",
            "display_name": "示例模型（production）",
            "status": "retired",
            "scope_key": "tenant:tnt_1",
        }
        assert "status" in (_model_diff(row, _spec()) or "")


class TestPolicyDiff:
    def test_missing(self) -> None:
        assert _policy_diff(None, _spec()) == "missing"

    def test_same_is_idempotent(self) -> None:
        row = {"policy_id": "pol_1", "enabled": 1, "is_default": 0, "revision": 3}
        assert _policy_diff(row, _spec()) is None

    def test_enabled_flip_is_reported(self) -> None:
        row = {"policy_id": "pol_1", "enabled": 1, "is_default": 0, "revision": 3}
        assert "enabled" in (_policy_diff(row, _spec(enabled=False)) or "")

    def test_revision_is_ignored(self) -> None:
        """``revision`` 每次写都变；拿它比对会让「重复跑」永远判成有差异。"""
        row = {"policy_id": "pol_1", "enabled": 1, "is_default": 0, "revision": 99}
        assert _policy_diff(row, _spec()) is None


class TestSpecFromArgs:
    def test_defaults_are_derived_deterministically(self) -> None:
        args = Namespace(
            tenant=" tnt_1 ",
            stage="production",
            model_version_id=None,
            display_name=None,
            enabled=True,
            is_default=False,
            library=None,
        )
        spec = _spec_from_args(args)
        assert spec.tenant_id == "tnt_1"
        # 同样入参两次必须得到同一个 id，否则幂等无从谈起
        assert spec.model_version_id == _spec_from_args(args).model_version_id
        assert spec.model_version_id == f"{EXAMPLE_ID_PREFIX}production_v1"
        assert "示例" in spec.display_name
        assert spec.catalog_scope_key == "tenant:tnt_1"

    def test_example_adapter_key_is_explicitly_not_callable(self) -> None:
        """示例模型的 adapter_key 必须自曝「不可调用」，不能伪装成真适配器。"""
        assert "not_callable" in EXAMPLE_ADAPTER_KEY
