"""The SQL parser's tree and refusals, with no database: AND, OR and NOT bind as SQL does, IS [NOT]
NULL and a parenthesised condition read, a CAST to STRING is the only cast, a text that is not a
query is INVALID_ARGUMENT, and a feature this server does not build is named as UNIMPLEMENTED."""

import pytest

from app.cloud.call import Refused
from app.cloud.data.google_sql_parse import parse, tokenize

KEY_IS_A = ("cmp", "=", ("key",), ("lit", "STRING", "a"))
KEY_IS_B = ("cmp", "=", ("key",), ("lit", "STRING", "b"))


def where_of(condition: str) -> tuple | None:
    return parse(f"SELECT _key FROM t WHERE {condition}").where


def test_and_binds_tighter_than_or_and_not_binds_tightest() -> None:
    assert where_of("_key = 'a' AND _key = 'b'") == ("and", KEY_IS_A, KEY_IS_B)
    assert where_of("_key = 'a' OR _key = 'b' AND _key = 'a'") == (
        "or",
        KEY_IS_A,
        ("and", KEY_IS_B, KEY_IS_A),
    )
    assert where_of("NOT _key = 'a'") == ("not", KEY_IS_A)


def test_is_null_and_is_not_null_are_tests_of_a_value() -> None:
    assert where_of("_key IS NULL") == ("isnull", ("key",), False)
    assert where_of("_key IS NOT NULL") == ("isnull", ("key",), True)


def test_a_parenthesised_condition_reads_as_its_inside() -> None:
    assert where_of("(_key = 'a')") == KEY_IS_A


def test_the_literals_true_false_and_null_are_read() -> None:
    assert where_of("TRUE") == ("lit", "BOOL", True)
    assert where_of("FALSE") == ("lit", "BOOL", False)
    assert where_of("NULL = _key") == ("cmp", "=", ("lit", "NULL", None), ("key",))


def test_a_cast_to_string_is_read_and_other_casts_are_not_built() -> None:
    assert where_of("CAST(_key AS STRING) = 'a'") == (
        "cmp",
        "=",
        ("cast", ("key",), "STRING"),
        ("lit", "STRING", "a"),
    )
    with pytest.raises(Refused) as caught:
        parse("SELECT CAST(_key AS BYTES) FROM t")
    assert caught.value.code == "UNIMPLEMENTED"
    with pytest.raises(Refused) as caught:
        parse("SELECT CAST(_key AS FLOAT64) FROM t")
    assert caught.value.code == "UNIMPLEMENTED"


def test_a_timestamp_constructor_takes_one_string_and_a_unix_millis_one_number() -> None:
    assert where_of("_key = TIMESTAMP('1970-01-01T00:00:01Z')") == (
        "cmp",
        "=",
        ("key",),
        ("lit", "TIMESTAMP", 10**6),
    )
    assert where_of("_key = TIMESTAMP('1970-01-01T00:00:01')") == (
        "cmp",
        "=",
        ("key",),
        ("lit", "TIMESTAMP", 10**6),
    )
    assert where_of("_key = TIMESTAMP_FROM_UNIX_MILLIS(3)") == (
        "cmp",
        "=",
        ("key",),
        ("lit", "TIMESTAMP", 3000),
    )


def test_a_negative_number_or_an_arithmetic_sign_is_not_built() -> None:
    with pytest.raises(Refused) as caught:
        parse("SELECT _key FROM t WHERE _key = -1")
    assert caught.value.code == "UNIMPLEMENTED"


def test_a_semicolon_after_the_query_is_allowed() -> None:
    assert parse("SELECT _key FROM t;").source == "t"


def test_a_query_with_a_trailing_word_is_invalid() -> None:
    with pytest.raises(Refused) as caught:
        parse("SELECT _key FROM t t2")
    assert caught.value.code == "INVALID_ARGUMENT"


@pytest.mark.parametrize(
    "text",
    [
        "SELECT (_key FROM t",
        "SELECT _key AS 5 FROM t",
        "SELECT _key FROM 5",
        "SELECT _key FROM t(5 => 1)",
        "SELECT _key FROM t(as_of => 1 as_of => 2)",
        "SELECT _key FROM t LIMIT _key",
        "SELECT cf[5] FROM t",
        "SELECT _key FROM t WHERE _key = TIMESTAMP(5)",
        "SELECT _key FROM t WHERE _key = TIMESTAMP_FROM_UNIX_MILLIS('x')",
        "SELECT _key FROM t WHERE _key = TIMESTAMP('yesterday')",
        "SELECT _key FROM t WHERE )",
        "SELECT _key FROM t WHERE _key = b'\\xZZ'",
        "SELECT _key FROM t #",
    ],
)
def test_a_text_that_is_not_a_query_is_invalid_argument(text: str) -> None:
    with pytest.raises(Refused) as caught:
        parse(text)
    assert caught.value.code == "INVALID_ARGUMENT"
    assert caught.value.message


@pytest.mark.parametrize(
    "text",
    [
        "WITH x AS (SELECT _key FROM t) SELECT _key FROM x",
        "SELECT DISTINCT _key FROM t",
        "SELECT _key FROM t WHERE _key = 'a' ORDER BY _key",
        "SELECT _key FROM t GROUP BY _key",
        "SELECT _key FROM t(foo => 1)",
        "SELECT _key FROM t(with_history => true)",
        "SELECT _key FROM t WHERE _key = 'a' UNION ALL SELECT _key FROM u",
        "SELECT _key FROM t WHERE ABS(_key) = 1",
    ],
)
def test_a_feature_this_server_does_not_build_is_unimplemented(text: str) -> None:
    with pytest.raises(Refused) as caught:
        parse(text)
    assert caught.value.code == "UNIMPLEMENTED"


def test_more_than_a_hundred_columns_are_refused() -> None:
    columns = ", ".join(["_key"] * 101)
    with pytest.raises(Refused) as caught:
        parse(f"SELECT {columns} FROM t")
    assert caught.value.code == "INVALID_ARGUMENT"


def test_more_than_two_thousand_tokens_are_refused() -> None:
    with pytest.raises(Refused) as caught:
        tokenize("1 " * 2100)
    assert caught.value.code == "INVALID_ARGUMENT"


def test_a_condition_nested_deeper_than_the_limit_is_refused() -> None:
    text = "SELECT _key FROM t WHERE " + "(" * 30 + "_key = 'a'" + ")" * 30
    with pytest.raises(Refused) as caught:
        parse(text)
    assert caught.value.code == "INVALID_ARGUMENT"
