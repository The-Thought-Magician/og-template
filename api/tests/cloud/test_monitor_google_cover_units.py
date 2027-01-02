"""Google's monitor helpers, called directly: names and page tokens, the value and filter parsers,
the series reads, the alignment and reduction of points, and the gRPC forms. Each refusal and each
kind of value is checked with the answer it must give. No database and no cloud are used."""

import base64
from datetime import UTC, datetime
from typing import Any

import pytest

from app.cloud.monitor import (
    google_config,
    google_filter,
    google_grpc,
    google_names,
    google_series,
    metrics,
)
from app.cloud.monitor.budget import Budget
from app.cloud.monitor.common import Problem

AT = datetime(2027, 1, 1, 12, 0, tzinfo=UTC)


def _raw(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


# Names, times, page tokens and page sizes ------------------------------------------------------


def test_a_time_from_a_client_is_refused_when_it_is_not_text_or_is_too_long() -> None:
    with pytest.raises(Problem):
        google_names.moment(5)
    with pytest.raises(Problem):
        google_names.moment("2027-01-01T00:00:00Z" + "0" * 50)


def test_a_time_with_no_zone_is_read_as_utc() -> None:
    assert google_names.moment("2027-01-01T12:00:00") == AT


def test_a_page_token_is_refused_when_it_is_not_text_or_is_too_long() -> None:
    with pytest.raises(Problem):
        google_names.unseal(5)
    with pytest.raises(Problem):
        google_names.unseal("a" * 2049)


def test_a_page_token_is_refused_when_it_is_not_base64_or_not_an_object() -> None:
    with pytest.raises(Problem):
        google_names.unseal("!!!!")
    with pytest.raises(Problem):
        google_names.unseal(_raw(b"[1]"))


def test_a_page_token_for_another_list_is_refused() -> None:
    token = google_names.seal({"at": 2, "for": "other"})
    with pytest.raises(Problem):
        google_names.take_page([1, 2, 3, 4], 2, token, "this")


def test_a_page_token_with_a_negative_position_is_refused() -> None:
    token = google_names.seal({"at": -1, "for": "this"})
    with pytest.raises(Problem):
        google_names.take_page([1, 2, 3, 4], 2, token, "this")


def test_a_page_token_with_a_position_gives_the_next_page() -> None:
    items = [1, 2, 3, 4, 5]
    first, token = google_names.take_page(items, 2, None, "this")
    assert first == [1, 2]
    second, next_token = google_names.take_page(items, 2, token, "this")
    assert second == [3, 4]
    last, end = google_names.take_page(items, 2, next_token, "this")
    assert last == [5]
    assert end is None


def test_a_text_field_is_refused_when_it_is_not_text_too_long_or_empty_when_required() -> None:
    with pytest.raises(Problem):
        google_names.text_of({"key": 5}, "key")
    with pytest.raises(Problem):
        google_names.text_of({"key": "abcdef"}, "key", limit=3)
    with pytest.raises(Problem):
        google_names.text_of({"key": ""}, "key", required=True)
    with pytest.raises(Problem):
        google_names.text_of({}, "key", required=True)


def test_a_flag_is_refused_unless_it_is_true_or_false() -> None:
    assert google_names.flag(None) is False
    assert google_names.flag(True) is True
    with pytest.raises(Problem):
        google_names.flag("yes")


def test_an_update_mask_is_split_and_refused_when_it_names_too_many_fields() -> None:
    assert google_names.mask_of(" a , b ,") == ["a", "b"]
    assert google_names.mask_of("") is None
    with pytest.raises(Problem):
        google_names.mask_of(",")
    with pytest.raises(Problem):
        google_names.mask_of(",".join(f"f{i}" for i in range(51)))


# Series: labels, points, types, durations, alignment, reduction -----------------------------------


def test_series_labels_are_refused_when_they_are_not_a_map_of_text() -> None:
    with pytest.raises(Problem):
        google_series._labels(5, "labels")
    with pytest.raises(Problem):
        google_series._labels({"queue": 5}, "labels")
    assert google_series._labels(None, "labels") == {}


def test_a_series_is_refused_when_its_resource_has_no_type() -> None:
    with pytest.raises(Problem):
        google_series.stored_labels({"metric": {"type": "m"}, "resource": "bad"})
    with pytest.raises(Problem):
        google_series.stored_labels({"metric": {"type": "m"}, "resource": {"type": 5}})


def test_a_read_with_too_many_periods_is_refused() -> None:
    start = datetime(2027, 1, 1, tzinfo=UTC)
    with pytest.raises(Problem):
        google_series.check_cells(start, start.replace(day=4), 1, 1)


def test_points_are_refused_when_they_are_malformed() -> None:
    with pytest.raises(Problem):
        google_series._points_in({}, [5])
    with pytest.raises(Problem):
        google_series._points_in({}, [{"interval": {"endTime": "2027-01-01T12:00:00Z"}}, 5])
    with pytest.raises(Problem):
        google_series._points_in({}, [{"interval": {}}])
    reversed_times = {
        "interval": {"startTime": "2027-01-01T12:01:00Z", "endTime": "2027-01-01T12:00:00Z"}
    }
    with pytest.raises(Problem):
        google_series._points_in({}, [reversed_times])


def test_a_point_value_is_read_by_its_kind() -> None:
    at = AT
    boolean = google_series._point({"boolValue": True}, at, 0)
    assert boolean.total == 1.0
    integer = google_series._point({"int64Value": "12"}, at, 0)
    assert integer.total == 12.0
    distribution = google_series._point({"distributionValue": {"count": 2, "mean": 1.5}}, at, 60)
    assert (distribution.count, distribution.total, distribution.period) == (2, 3.0, 60)


def test_a_point_value_is_refused_when_it_has_no_kind_or_a_bad_number() -> None:
    with pytest.raises(Problem):
        google_series._point({}, AT, 0)
    with pytest.raises(Problem):
        google_series._point({"stringValue": "x"}, AT, 0)
    with pytest.raises(Problem):
        google_series._point({"doubleValue": 1, "boolValue": True}, AT, 0)
    with pytest.raises(Problem):
        google_series._point({"int64Value": "twelve"}, AT, 0)
    with pytest.raises(Problem):
        google_series._point({"doubleValue": "many"}, AT, 0)


def test_the_metric_type_of_a_filter_with_and_is_found() -> None:
    tree = google_filter.parse(
        'metric.type = "custom.googleapis.com/jobs" AND metric.label.q = "a"'
    )
    assert google_series._tree_type(tree) == "custom.googleapis.com/jobs"


def test_a_duration_is_refused_when_it_is_not_seconds_or_is_out_of_range() -> None:
    assert google_series.duration(None, "duration", limit=10) == 0
    assert google_series.duration("60s", "duration", limit=100) == 60
    with pytest.raises(Problem):
        google_series.duration("60", "duration", limit=100)
    with pytest.raises(Problem):
        google_series.duration("sixtys", "duration", limit=100)
    with pytest.raises(Problem):
        google_series.duration("-5s", "duration", limit=100)
    with pytest.raises(Problem):
        google_series.duration("500s", "duration", limit=100)


def test_an_aligner_is_a_statistic_or_refused() -> None:
    stat = metrics.Statistic("Average")
    assert google_series._aligned(stat, 60, "ALIGN_NONE") is stat
    percentile = google_series._aligned(stat, 60, "ALIGN_PERCENTILE_95")
    assert (percentile.name, percentile.percent) == ("percentile", 95.0)
    assert google_series._aligned(stat, 60, "ALIGN_MAX").name == "Maximum"
    with pytest.raises(Problem):
        google_series._aligned(stat, 60, "ALIGN_BOGUS")


def test_a_rate_aligned_value_is_divided_by_its_period() -> None:
    bucket = metrics.Bucket(start=AT, count=1, total=120.0, low=120.0, high=120.0, values=(120.0,))
    stat = metrics.Statistic("Sum")
    assert google_series._value(bucket, stat, 60, "ALIGN_RATE") == 2.0
    assert google_series._value(bucket, stat, 60, "ALIGN_MEAN") == 120.0


@pytest.mark.parametrize(
    ("reducer", "expected"),
    [
        ("REDUCE_SUM", 6.0),
        ("REDUCE_MEAN", 2.0),
        ("REDUCE_MIN", 1.0),
        ("REDUCE_MAX", 3.0),
        ("REDUCE_COUNT", 3.0),
    ],
)
def test_the_values_of_series_are_reduced_by_the_reducer(reducer: str, expected: float) -> None:
    assert google_series._reduce([1.0, None, 2.0, 3.0], reducer) == expected


def test_a_reduction_of_no_values_is_none_and_an_unknown_reducer_is_refused() -> None:
    assert google_series._reduce([None, None], "REDUCE_SUM") is None
    with pytest.raises(Problem):
        google_series._reduce([1.0], "REDUCE_BOGUS")


# Filters: tokens, parse, and each comparison ---------------------------------------------------


def test_a_filter_with_a_character_it_does_not_know_is_refused() -> None:
    with pytest.raises(Problem):
        google_filter.parse('metric.type = "a" ~ "b"')


def test_a_filter_with_a_parenthesis_not_closed_is_refused() -> None:
    with pytest.raises(Problem):
        google_filter.parse('(metric.type = "a"')


def test_a_parenthesis_that_is_not_closed_is_refused_in_plain_words() -> None:
    with pytest.raises(Problem, match="parenthesis is not closed"):
        google_filter.parse('(a = "b"')
    assert google_filter.parse('(a = "b")') == ("cmp", "a", "=", "b")


def test_a_filter_with_an_operator_where_a_word_should_be_is_refused() -> None:
    with pytest.raises(Problem):
        google_filter.parse("= x")
    with pytest.raises(Problem):
        google_filter.parse("a = =")


def test_the_values_of_a_row_are_read_through_lists_and_skip_nothing_else() -> None:
    found = google_filter._values({"labels": ["x", "y"], "other": None, "n": 5})
    assert sorted(found) == ["5", "x", "y"]


def test_a_time_that_is_not_iso_or_not_a_time_is_not_a_moment() -> None:
    assert google_filter._moment("abc") is None
    assert google_filter._moment("2027-13-45T00:00:00Z") is None
    assert google_filter._moment("2027-01-01T12:00:00Z") == AT


def test_a_comparison_of_a_list_or_a_map_or_a_bool_or_a_number() -> None:
    assert google_filter._compare(["a", "b"], "=", "b") is True
    assert google_filter._compare({"a": 1}, "=", "1") is False
    assert google_filter._compare(True, "=", "true") is True
    assert google_filter._compare(5, "=", "abc") is False
    assert google_filter._compare(5, "<", "7") is True


def test_every_order_operator_compares_the_way_it_reads() -> None:
    assert google_filter._order("a", "!=", "b") is True
    assert google_filter._order(1, "<=", 1) is True
    assert google_filter._order(2, ">", 1) is True
    assert google_filter._order(1, ">=", 2) is False


async def test_a_filter_with_the_same_regular_expression_twice_is_evaluated() -> None:
    tree = google_filter.parse('textPayload =~ "err.*" AND textPayload =~ "err.*"')
    rows: list[dict[str, Any]] = [{"textPayload": "error one"}, {"textPayload": "fine"}]
    flags = await google_filter.evaluate(tree, rows, Budget())
    assert flags == [True, False]


# gRPC forms ------------------------------------------------------------------------------------


def test_a_form_that_takes_its_name_from_the_body_needs_the_body_message() -> None:
    with pytest.raises(ValueError):
        google_grpc._form("PATCH", "/v3/{name}", from_sub=True)


def test_a_form_takes_its_name_from_the_body_message_when_it_says_so() -> None:
    form = google_grpc._form("PATCH", "/v3/{name}", sub="alertPolicy", from_sub=True)
    verb, path, query, payload = form({"alertPolicy": {"name": "projects/P/alertPolicies/1"}})
    assert (verb, path) == ("PATCH", "/v3/projects/P/alertPolicies/1")
    assert query == {}
    assert payload == {"name": "projects/P/alertPolicies/1"}


def test_json_values_are_flattened_into_query_values() -> None:
    values: dict[str, list[str]] = {}
    google_grpc._flat({"a": {"b": [1, 2]}, "c": True, "d": 3}, "", values)
    assert values == {"a.b": ["1", "2"], "c": ["true"], "d": ["3"]}


def test_a_mask_in_the_query_is_sent_only_when_the_body_has_it() -> None:
    form = google_grpc._form("PATCH", "/v3/{name}", sub="alertPolicy", query_keys=("updateMask",))
    _, _, query, _ = form(
        {"name": "projects/P/alertPolicies/1", "alertPolicy": {"displayName": "x"}}
    )
    assert query == {}


def test_a_config_name_must_hold_its_collection_and_an_id() -> None:
    with pytest.raises(Problem):
        google_config.item_split("projects/P/other/x", "sinks")
    with pytest.raises(Problem):
        google_config.item_split("projects/P/sinks/", "sinks")
    assert google_config.item_split("projects/P/sinks/audit", "sinks") == ("projects/P", "audit")


def test_a_location_name_must_have_an_id() -> None:
    with pytest.raises(Problem):
        google_config.locations("projects/P/locations/")
    assert google_config.locations("projects/P/locations/global")["locationId"] == "global"
