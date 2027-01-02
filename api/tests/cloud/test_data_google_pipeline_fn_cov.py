"""The pipeline's functions, checked without a database: an absent argument gives an absent
answer, a conditional takes the branch its flag names, equality and membership are the same
comparisons a query makes, and a math function gives no answer where the math has none."""

from app.cloud.data import google_pipeline_fn as fx

from .test_data_google_pipeline_units import NAME, call, ev, num

TRUE = {"booleanValue": True}
FALSE = {"booleanValue": False}
ABSENT = {"fieldReferenceValue": "missing"}


def test_an_absent_argument_makes_xor_and_the_math_absent() -> None:
    assert ev(call("xor", TRUE, ABSENT)) is None
    assert ev(call("sqrt", ABSENT)) is None
    assert ev(call("abs", ABSENT)) is None


def test_a_conditional_takes_the_branch_its_flag_names() -> None:
    assert ev(call("conditional", TRUE, num(1), num(2))) == num(1)
    assert ev(call("conditional", FALSE, num(1), num(2))) == num(2)
    assert ev(call("conditional", ABSENT, num(1), num(2))) == num(2)


def test_not_equal_is_the_negation_of_equal_and_absent_when_either_side_is() -> None:
    assert ev(call("not_equal", num(1), num(1))) == FALSE
    assert ev(call("not_equal", num(1), num(2))) == TRUE
    assert ev(call("not_equal", num(1), ABSENT)) is None


def test_equal_any_needs_a_value_and_an_array() -> None:
    arr = {"arrayValue": {"values": [num(1), num(2)]}}
    assert ev(call("equal_any", num(2), arr)) == TRUE
    assert ev(call("not_equal_any", num(3), arr)) == TRUE
    assert ev(call("equal_any", num(1), num(1))) is None
    assert ev(call("equal_any", ABSENT, arr)) is None


def test_pow_gives_no_answer_where_the_float_math_fails() -> None:
    assert ev(call("pow", num(0), num(-1))) is None
    assert ev(call("pow", num(10), num(400))) is None


def test_abs_keeps_an_integer_and_a_double_as_what_they_are() -> None:
    assert ev(call("abs", num(-3))) == num(3)
    assert ev(call("abs", {"doubleValue": -2.5})) == {"doubleValue": 2.5}


def test_a_named_function_without_a_document_name_is_absent() -> None:
    assert fx.evaluate(call("document_id"), {}, None) is None
    assert ev(call("document_id")) == {"stringValue": "u1"}
    assert NAME.endswith("/u1")
