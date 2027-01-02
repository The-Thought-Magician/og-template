"""DynamoDB expression parsing, pure, for the limits and the shapes the other expression tests
leave out: a value or a name that the expression does not use, a reference key of the wrong
form, more than 300 operators, nesting deeper than 64, a function with no arguments, an IN
list of more than 100 members, an operand that is neither a name nor a value, a keyword used
as a name, a projection that is not a path, an update whose target is not a path, and an ADD
whose operand is not a value."""

from typing import Any

import pytest

from app.cloud.call import Refused
from app.cloud.data import amazon_expr as expr

NUM_ONE: dict[str, Any] = {"N": "1"}


def names(name_map: dict[str, str] | None = None, value_map: dict | None = None) -> expr.Names:
    values = {":one": NUM_ONE} if value_map is None else value_map
    return expr.Names(names=name_map or {}, values=values)


def refused_with(text: str, make_names: expr.Names | None = None) -> str:
    """The error code a condition is refused with; the expression must be refused."""
    with pytest.raises(Refused) as caught:
        expr.condition(text, make_names or names())
    return caught.value.code


def test_an_expression_value_the_expression_does_not_use_is_refused() -> None:
    reference = names(value_map={":one": NUM_ONE, ":extra": NUM_ONE})
    expr.condition("s = :one", reference)
    with pytest.raises(Refused) as caught:
        reference.check_all_used()
    assert caught.value.code == "ValidationException"
    assert ":extra" in caught.value.message


def test_a_name_key_must_begin_with_a_hash() -> None:
    with pytest.raises(Refused) as caught:
        expr.check_map_references({"x": "a"}, {})
    assert caught.value.code == "ValidationException"


def test_a_value_key_must_begin_with_a_colon_and_be_at_most_255_bytes() -> None:
    with pytest.raises(Refused):
        expr.check_map_references({}, {"one": NUM_ONE})
    with pytest.raises(Refused):
        expr.check_map_references({}, {":" + "v" * 300: NUM_ONE})


def test_a_well_formed_reference_map_is_accepted() -> None:
    expr.check_map_references({"#a": "s"}, {":one": NUM_ONE})


def test_more_than_300_operators_in_one_expression_is_refused() -> None:
    text = " OR ".join(["s = :one"] * 200)
    assert refused_with(text) == "ValidationException"


def test_nesting_deeper_than_64_levels_is_refused() -> None:
    text = "(" * 70 + "s = :one" + ")" * 70
    assert refused_with(text) == "ValidationException"


def test_a_function_with_no_arguments_is_refused() -> None:
    assert refused_with("begins_with()") == "ValidationException"


def test_an_in_list_of_more_than_100_members_is_refused() -> None:
    text = "s IN (" + ", ".join([":one"] * 101) + ")"
    assert refused_with(text) == "ValidationException"


def test_an_operand_that_is_neither_a_name_nor_a_value_is_refused() -> None:
    assert refused_with("s = )") == "ValidationException"


def test_a_keyword_cannot_be_an_attribute_name() -> None:
    assert refused_with("AND = :one") == "ValidationException"


def test_a_projection_lists_only_attribute_paths() -> None:
    with pytest.raises(Refused) as caught:
        expr.projection("size(s)", names())
    assert caught.value.code == "ValidationException"


def test_an_update_target_must_be_a_path() -> None:
    with pytest.raises(Refused) as caught:
        expr.update("SET :one = s", names())
    assert caught.value.code == "ValidationException"


def test_an_add_takes_a_value_placeholder_not_an_attribute() -> None:
    with pytest.raises(Refused) as caught:
        expr.update("ADD n nope", names())
    assert caught.value.code == "ValidationException"
    assert expr.update("ADD n :one", names())[0][0] == "ADD"


def test_a_function_name_without_an_open_bracket_is_an_attribute_name() -> None:
    node = expr.condition("begins_with = :one", names())
    assert node[0] == "cmp"
    assert node[2] == ("path", (("name", "begins_with"),))


def test_an_update_function_takes_exactly_two_arguments() -> None:
    with pytest.raises(Refused) as caught:
        expr.update("SET a = if_not_exists(x)", names())
    assert caught.value.code == "ValidationException"
