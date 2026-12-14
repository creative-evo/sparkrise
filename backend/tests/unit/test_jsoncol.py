"""``common.jsoncol`` 的单元测试：**字符串输入是防回归的核心用例**。

## 为什么这里必须测 JSON 字符串

全仓查询都是 ``text()`` + ``:name`` 的裸 SQL，没有列类型信息，``asyncmy``
对 ``json`` 列**不做反序列化**，返回的是一段 ``str``：::

    SELECT content_style FROM plan_plan  →  '{"tone": "真诚"}'

所以「JSON 列值是字符串」不是异常路径，而是**唯一真实路径**。
只测 ``dict`` 输入的测试永远是绿的，也正是线上 500 的来源。
"""

from __future__ import annotations

import pytest

from sparkrise.common.jsoncol import (
    JsonColumnDecodeError,
    json_dict,
    json_list,
)


class TestJsonDict:
    def test_dict_input_is_copied(self) -> None:
        raw = {"tone": "真诚"}
        out = json_dict(raw)
        assert out == {"tone": "真诚"}
        assert out is not raw, "必须返回新 dict，改它不能影响行对象"

    def test_json_string_is_parsed(self) -> None:
        """真实驱动返回的形状：JSON 字符串。"""
        assert json_dict('{"tone": "真诚", "length": "60s"}') == {
            "tone": "真诚",
            "length": "60s",
        }

    def test_bytes_input_is_parsed(self) -> None:
        assert json_dict(b'{"a": 1}') == {"a": 1}

    def test_bytearray_input_is_parsed(self) -> None:
        assert json_dict(bytearray(b'{"a": 1}')) == {"a": 1}

    def test_none_becomes_empty(self) -> None:
        assert json_dict(None) == {}

    def test_empty_string_becomes_empty(self) -> None:
        assert json_dict("   ") == {}

    def test_invalid_json_degrades_to_empty(self) -> None:
        assert json_dict("{not json") == {}

    def test_json_array_is_not_a_dict(self) -> None:
        """``'[]'`` 不能当成 dict —— 否则 ``.get()`` 会在运行时炸。"""
        assert json_dict("[]") == {}

    def test_json_scalar_is_not_a_dict(self) -> None:
        assert json_dict('"seed"') == {}
        assert json_dict("42") == {}

    def test_string_is_never_iterated_char_by_char(self) -> None:
        """老写法 ``dict("...")`` 抛 ValueError；新写法不抛且不产生字符键。"""
        out = json_dict('{"k": "v"}')
        assert set(out) == {"k"}, f"出现字符键说明又退化成逐字符迭代：{out}"


class TestJsonDictStrict:
    def test_strict_parses_valid_string(self) -> None:
        assert json_dict('{"a": 1}', strict=True) == {"a": 1}

    def test_strict_raises_on_invalid_json(self) -> None:
        with pytest.raises(JsonColumnDecodeError):
            json_dict("{broken", strict=True)

    def test_strict_raises_on_none(self) -> None:
        with pytest.raises(JsonColumnDecodeError):
            json_dict(None, strict=True)

    def test_strict_raises_on_wrong_top_level_type(self) -> None:
        with pytest.raises(JsonColumnDecodeError):
            json_dict("[]", strict=True)

    def test_strict_raises_on_unsupported_type(self) -> None:
        with pytest.raises(JsonColumnDecodeError):
            json_dict(3.14, strict=True)

    def test_error_message_names_the_column(self) -> None:
        with pytest.raises(JsonColumnDecodeError, match="plan_plan.content_style"):
            json_dict("{broken", strict=True, column="plan_plan.content_style")


class TestJsonList:
    def test_list_input_is_copied(self) -> None:
        raw = ["a", "b"]
        out = json_list(raw)
        assert out == ["a", "b"]
        assert out is not raw

    def test_json_string_is_parsed(self) -> None:
        assert json_list('["露营", "通勤"]') == ["露营", "通勤"]

    def test_string_is_not_split_into_characters(self) -> None:
        """``list("...")`` 不抛错但得到字符列表——这是最隐蔽的错。"""
        out = json_list('["露营"]')
        assert out == ["露营"], f"退化成字符列表：{out[:6]}"
        assert all(len(str(x)) > 1 for x in out)

    def test_bytes_input_is_parsed(self) -> None:
        assert json_list(b'[1, 2]') == [1, 2]

    def test_none_becomes_empty(self) -> None:
        assert json_list(None) == []

    def test_invalid_json_degrades_to_empty(self) -> None:
        assert json_list("[1,") == []

    def test_json_object_is_not_a_list(self) -> None:
        assert json_list('{"a": 1}') == []

    def test_empty_string_becomes_empty(self) -> None:
        assert json_list("") == []

    def test_strict_raises_on_invalid_json(self) -> None:
        with pytest.raises(JsonColumnDecodeError):
            json_list("[1,", strict=True)

    def test_strict_raises_on_object(self) -> None:
        with pytest.raises(JsonColumnDecodeError):
            json_list('{"a": 1}', strict=True)

    def test_elements_keep_their_json_types(self) -> None:
        """不强制转 str：``json_list`` 只负责「还原成 Python 值」。"""
        assert json_list('[1, "b", null]') == [1, "b", None]
