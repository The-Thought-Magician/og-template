"""Azure's monitor helpers without the database or a call: the limits of a duration and of a time,
the refusals of a query's arguments and waits, a body that is not an object, and the shapes of the
query language that a query can read. No cloud is called."""

from collections.abc import Callable

import pytest

from app.cloud.call import Request
from app.cloud.monitor import azure_kql, azure_kql_eval, azure_query, azure_time
from app.cloud.monitor.azure_common import object_body
from app.cloud.monitor.common import Problem

NOW = azure_kql_eval.Env(now=azure_time.moment("2027-01-01T12:00:00Z"))


def refused(action: Callable[[], object]) -> Problem:
    with pytest.raises(Problem) as raised:
        action()
    return raised.value


def test_a_duration_is_at_most_twelve_years() -> None:
    assert azure_time.seconds_of("P2D", "timespan") == 172_800
    error = refused(lambda: azure_time.seconds_of("P5000D", "timespan"))
    assert error.kind == "invalid"
    assert "twelve years" in error.message


def test_a_time_is_between_the_years_1900_and_9000() -> None:
    assert azure_time.moment("2027-06-01T00:00:00").tzinfo is not None
    error = refused(lambda: azure_time.moment("0001-01-01T00:00:00Z"))
    assert "between the years 1900 and 9000" in error.message


def test_a_body_that_is_not_an_object_is_refused() -> None:
    request = Request(method="PUT", raw_path="/", query="", headers={}, body=b"[1]", request_id="x")
    error = refused(lambda: object_body(request))
    assert error.message == "The body must be a JSON object."


def test_a_query_wait_is_a_number_of_seconds_in_range() -> None:
    assert azure_query._wait({"wait": "5"}) == 5
    assert azure_query._wait({}) == azure_query.DEFAULT_WAIT
    assert refused(lambda: azure_query._wait({"wait": "0"})).kind == "invalid"


def test_a_query_names_one_to_the_most_workspaces() -> None:
    assert azure_query._scopes(["W1", "w1", "w2"]) == ["w1", "w2"]
    assert refused(lambda: azure_query._scopes([])).kind == "invalid"
    too_many = [f"w{index}" for index in range(azure_query.MAX_SCOPES + 1)]
    assert refused(lambda: azure_query._scopes(too_many)).kind == "invalid"


def test_a_refusal_of_a_read_keeps_its_kind_when_it_is_not_a_bad_query() -> None:
    bad = azure_query._failed(Problem("invalid", "the query is wrong"))
    assert (bad.status, bad.code) == (400, azure_query.QUERY_ERROR)
    missing = azure_query._failed(Problem("missing", "not here"))
    assert missing.code != azure_query.QUERY_ERROR


def test_the_parser_refuses_what_is_not_a_query() -> None:
    assert refused(lambda: azure_kql.parse("T | 5")).kind == "invalid"
    assert refused(lambda: azure_kql.parse("T | project 'x'")).kind == "invalid"
    too_many = ", ".join(f"c{index}" for index in range(azure_kql.MAX_NAMES + 1))
    assert refused(lambda: azure_kql.parse(f"T | project {too_many}")).kind == "invalid"
    assert refused(lambda: azure_kql.parse("T | where A foo 1")).kind == "invalid"
    assert refused(lambda: azure_kql.parse("T | where A == 9999999999d")).kind == "invalid"


def test_a_bracketed_column_a_unary_minus_and_null_read_as_values() -> None:
    column = azure_kql.parse("T | where ['My Col'] == 1").ops[0][1]
    assert column[2] == ("col", "My Col")
    negated = azure_kql.parse("T | where -Size < 0").ops[0][1]
    assert azure_kql_eval.value(negated, {"Size": 7}, NOW, 0) is True
    nothing = azure_kql.parse("T | where Empty == null").ops[0][1]
    assert nothing[3] == ("lit", None)


def test_a_word_after_a_column_that_is_not_an_operator_is_refused() -> None:
    assert refused(lambda: azure_kql.parse("T | where A foo 'x'")).kind == "invalid"
    assert refused(lambda: azure_kql.parse("T | where A matches 'x'")).kind == "invalid"
