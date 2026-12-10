"""The shared strict JSON reader refuses a repeated key and a non-finite
number (#421)."""

import json
from decimal import Decimal

import pytest

from sil import strict_json


@pytest.mark.parametrize("text, message", [
    ('{"a": 1, "a": 2}', "object '' repeats key 'a'"),
    ('{"p": {"q": {"x": 1, "x": 2}}}', "object '/p/q' repeats key 'x'"),
    ('[0, {"k": 1, "k": 2}]', "object '/1' repeats key 'k'"),
    ('{"c": [{}, {"k/~": 1, "k/~": 1}]}', "object '/c/1' repeats key 'k/~'"),
])
def test_a_repeated_key_is_refused_with_its_pointer(text, message):
    with pytest.raises(strict_json.RepeatedKey) as raised:
        strict_json.loads(text)

    assert str(raised.value) == message


def test_every_repeat_is_reported():
    with pytest.raises(strict_json.RepeatedKey) as raised:
        strict_json.loads('{"a": 1, "a": 2, "b": {"c": 1, "c": 2}}')

    assert sorted(raised.value.repeats) == [((), "a"), (("b",), "c")]


@pytest.mark.parametrize("literal", ["NaN", "Infinity", "-Infinity", "1e999",
                                     "-1e999"])
def test_a_non_finite_number_is_refused_with_its_literal(literal):
    with pytest.raises(strict_json.NonFiniteNumber) as raised:
        strict_json.loads(f'{{"v": [{literal}]}}')

    assert literal.lstrip("-") in str(raised.value)


@pytest.mark.parametrize("text, message", [
    ('{"v": [1, NaN]}', "invalid literal 'NaN' at '/v/1'"),
    ('{"a": {"b/c": -Infinity}}', "invalid literal '-Infinity' at '/a/b~1c'"),
    ('[{"x": 1e999}]', "number overflow parsing '1e999' at '/0/x'"),
    ("NaN", "invalid literal 'NaN' at ''"),
    ('{"v": 1, "w": [Infinity, NaN]}', "invalid literal 'Infinity' at '/w/0'"),
])
def test_a_non_finite_number_is_refused_with_its_location(text, message):
    with pytest.raises(strict_json.NonFiniteNumber) as raised:
        strict_json.loads(text)

    assert str(raised.value) == message


def test_a_non_finite_number_in_a_dropped_value_is_refused_without_location():
    with pytest.raises(strict_json.NonFiniteNumber) as raised:
        strict_json.loads('{"v": NaN, "v": 1}')

    assert str(raised.value) == "invalid literal 'NaN'"


def test_a_non_finite_number_is_refused_before_a_repeated_key():
    # As before the location was added: a non-finite number refuses the
    # document whatever its other defects are.
    with pytest.raises(strict_json.NonFiniteNumber) as raised:
        strict_json.loads('{"a": 1, "a": 2, "b": NaN}')

    assert str(raised.value) == "invalid literal 'NaN' at '/b'"


def test_a_non_finite_number_is_refused_with_parse_float():
    with pytest.raises(strict_json.NonFiniteNumber) as raised:
        strict_json.loads('{"v": 1e999}', parse_float=Decimal)

    assert str(raised.value) == "number overflow parsing '1e999' at '/v'"


@pytest.mark.parametrize("keyword, message", [
    ("parse_float", "number overflow parsing '2.5' at '/v/0'"),
    ("parse_int", "number overflow parsing '7' at '/v/1'"),
])
def test_a_non_finite_float_that_a_parser_returns_is_refused(keyword, message):
    with pytest.raises(strict_json.NonFiniteNumber) as raised:
        strict_json.loads('{"v": [2.5, 7]}',
                          **{keyword: lambda text: float("inf")})

    assert str(raised.value) == message


def test_a_refusal_is_a_value_error():
    for text in ('{"a": 1, "a": 2}', "NaN"):
        with pytest.raises(ValueError):
            strict_json.loads(text)


def test_a_valid_document_loads_as_json_loads_does():
    text = '{"a": {"b": [1, 2.5, -3e2, null, true, "s"]}, "c": [{"d": {}}]}'

    assert strict_json.loads(text) == json.loads(text)


def test_parse_float_and_parse_int_are_honoured():
    doc = strict_json.loads('{"f": 0.1, "i": 7}', parse_float=Decimal,
                            parse_int=str)

    assert doc == {"f": Decimal("0.1"), "i": "7"}
    assert isinstance(doc["f"], Decimal)


def test_pointer_escapes_tilde_and_slash():
    assert strict_json.pointer(("a/b", "c~d", 0)) == "/a~1b/c~0d/0"
