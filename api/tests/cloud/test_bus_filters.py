"""The SQL filter grammar and its three-valued logic, and the SQL actions. No database is used."""

from __future__ import annotations

import pytest

from app.cloud.bus.filters import (
    Bag,
    FilterError,
    FilterException,
    assign,
    matches,
    parse,
    parse_action,
)


def fits(text: str, system: dict | None = None, user: dict | None = None) -> bool:
    return matches(parse(text), Bag(system=system or {}, user=user or {}))


def test_comparisons_and_the_boolean_operators_with_known_values() -> None:
    assert fits("color = 'red' AND size > 3", user={"color": "red", "size": 4})
    assert not fits("color = 'red' AND size > 3", user={"color": "red", "size": 2})
    assert fits("color = 'blue' OR size >= 4", user={"color": "red", "size": 4})
    assert fits("NOT color = 'blue'", user={"color": "red"})
    assert fits("color <> 'blue'", user={"color": "red"})
    assert fits("color != 'blue'", user={"color": "red"})


def test_a_missing_application_property_is_unknown_and_does_not_fit() -> None:
    assert not fits("color = 'red'", user={})
    assert not fits("NOT color = 'red'", user={})
    assert fits("color IS NULL")
    assert fits("color IS NOT NULL", user={"color": "red"})


def test_unknown_follows_sql_through_and_or() -> None:
    assert fits("missing = 1 OR size = 2", user={"size": 2})
    assert not fits("missing = 1 AND size = 2", user={"size": 2})
    assert not fits("missing = 1 AND size = 3", user={"size": 2})


def test_in_and_not_in() -> None:
    assert fits("color IN ('red', 'blue')", user={"color": "blue"})
    assert not fits("color NOT IN ('red', 'blue')", user={"color": "blue"})
    assert not fits("color NOT IN ('red')", user={})


def test_like_with_wildcards_and_escape() -> None:
    assert fits("code LIKE 'ab%'", user={"code": "abcd"})
    assert fits("code LIKE 'a_c'", user={"code": "abc"})
    assert not fits("code NOT LIKE 'a%'", user={"code": "abc"})
    assert fits("code LIKE '50!%' ESCAPE '!'", user={"code": "50%"})
    assert not fits("code LIKE '50!%' ESCAPE '!'", user={"code": "500"})
    assert not fits("code LIKE 'a%' ESCAPE 'ab'", user={"code": "abc"})


def test_arithmetic_and_integer_division_rounds_toward_zero() -> None:
    assert fits("size / 2 = 2", user={"size": 5})
    assert fits("-7 / 2 = -3")
    assert fits("-7 % 3 = -1")
    assert fits("size * 2 + 1 = 11", user={"size": 5})
    assert fits("(size + 1) * 2 = 12", user={"size": 5})
    assert fits("1.5 + 1 = 2.5")
    assert fits("-size = -5", user={"size": 5})
    assert fits("7.5 % 2 = 1.5")
    assert not fits("size / 0 = 1", user={"size": 5})
    assert not fits("size + 'x' = 1", user={"size": 5})


def test_scopes_and_delimited_names() -> None:
    assert fits("sys.Label = 'order'", system={"label": "order"})
    assert fits("user.color = 'red'", user={"color": "red"})
    assert fits("[first color] = 'red'", user={"first color": "red"})
    assert fits('"size" = 1', user={"size": 1})
    assert fits("COLOR = 'red'", user={"color": "red"})


def test_a_missing_system_property_raises_the_exception() -> None:
    with pytest.raises(FilterException):
        matches(parse("sys.Label = 'x'"), Bag())
    with pytest.raises(FilterException):
        matches(parse("sys.Unknown = 'x'"), Bag())


def test_exists_is_two_valued() -> None:
    assert fits("EXISTS(color)", user={"color": "red"})
    assert not fits("EXISTS(color)", user={})
    assert fits("NOT EXISTS(sys.Label)", system={})
    assert fits("EXISTS(sys.Label)", system={"label": "x"})


def test_functions_and_strings_with_quotes() -> None:
    assert fits("property('color') = 'red'", user={"color": "red"})
    assert fits("p('color') = 'red'", user={"color": "red"})
    assert fits("newid() IS NOT NULL")
    assert not fits("property(1) = 'red'", user={"color": "red"})
    assert fits("name = 'it''s'", user={"name": "it's"})


def test_a_filter_that_is_not_a_condition_is_refused() -> None:
    assert parse("TRUE") == ("lit", True)
    assert parse("NULL") == ("lit", None)
    for text in [
        "",
        "color =",
        "color = 1 2",
        "'x'",
        "color IS 1",
        "size = 99999999999999999999",
        "color IN ()",
        "newid(1) = 'x'",
        "p() = 1",
        "a ~ b",
        "sys.Label",
        "a + 1",
        "EXISTS color",
        "[unclosed = 1",
        "color NOT 1",
        "EXISTS(color",
        "a = 1 OR",
        "(a = 1",
        "a AND AND b",
    ]:
        with pytest.raises(FilterError):
            parse(text)


def test_actions_read_the_old_values_and_keep_their_order() -> None:
    bag = Bag(user={"quantity": 10, "tag": "a"})
    changes = dict(assign(parse_action("SET quantity = quantity / 4; SET tag = 'b'"), bag))
    assert changes == {"quantity": 2, "tag": "b"}
    assert dict(assign(parse_action("SET a = 1, b = 2"), Bag())) == {"a": 1, "b": 2}
    assert dict(assign(parse_action("SET a = 1 SET b = 2"), Bag())) == {"a": 1, "b": 2}


def test_actions_set_application_properties_only() -> None:
    with pytest.raises(FilterError):
        parse_action("SET sys.Label = 'x'")
    with pytest.raises(FilterError):
        parse_action("x = 1")
    with pytest.raises(FilterError):
        parse_action("")
    with pytest.raises(FilterError):
        parse_action("SET x = 1 y")
