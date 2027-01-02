"""Pure tests of the Firestore pipeline functions, stages and backup rules: no database, no HTTP.
They cover the refusals and the edge cases the HTTP tests do not reach."""

import math
from datetime import UTC, datetime

import pytest

from app.cloud.call import Refused
from app.cloud.data import google_fs_backup as backup
from app.cloud.data import google_pipeline_stages as stages
from app.cloud.data.google_pipeline_base import Env
from app.cloud.data.google_pipeline_extra import EXTRA
from app.cloud.data.google_pipeline_fn import evaluate
from app.cloud.data.google_pipeline_vec import VEC, distance, nearest, vector_of

NOW = datetime(2027, 1, 1, tzinfo=UTC)


def num(value: int) -> dict:
    return {"integerValue": str(value)}


def text(value: str) -> dict:
    return {"stringValue": value}


def ts(value: str) -> dict:
    return {"timestampValue": value}


def arr(*values: dict) -> dict:
    return {"arrayValue": {"values": list(values)}}


def mapped(**fields: dict) -> dict:
    return {"mapValue": {"fields": fields}}


def fn(name: str, *args: dict) -> dict:
    return {"functionValue": {"name": name, "args": list(args)}}


def ref(path: str) -> dict:
    return {"fieldReferenceValue": path}


def var(name: str) -> dict:
    return {"variableReferenceValue": name}


def run(expr: dict, fields: dict | None = None, env: Env | None = None) -> dict | None:
    return evaluate(
        expr, fields or {"a": num(1)}, "projects/p/databases/d/documents/c/x", env=env or Env(NOW)
    )


# Expressions.


def test_the_evaluator_refuses_nested_pipelines_and_deep_expressions() -> None:
    with pytest.raises(Refused):
        run({"pipelineValue": {"stages": []}})
    deep = num(1)
    for _ in range(25):
        deep = fn("not", deep)
    with pytest.raises(Refused):
        run(deep)


def test_an_unbound_variable_is_refused_and_a_bound_one_is_read() -> None:
    with pytest.raises(Refused):
        run(var("missing"))
    assert run(var("x"), env=Env(NOW, {"x": num(4)})) == num(4)


def test_switch_takes_the_first_true_and_an_odd_default() -> None:
    assert run(fn("switch_on", fn("equal", num(1), num(1)), text("a"), text("b"))) == text("a")
    assert run(fn("switch_on", fn("equal", num(0), num(1)), text("a"), text("d"))) == text("d")
    assert run(fn("switch_on")) is None


def test_the_clock_is_needed_for_current_timestamp() -> None:
    with pytest.raises(Refused):
        run(fn("current_timestamp"), env=Env(None))
    assert "timestampValue" in (run(fn("current_timestamp")) or {})


def test_lambdas_need_their_arguments_and_a_name() -> None:
    with pytest.raises(Refused):
        run(fn("array_filter", arr(num(1))))
    with pytest.raises(Refused):
        run(fn("array_transform", arr(num(1)), text("t"), text("i")))
    with pytest.raises(Refused):
        run(fn("array_filter", arr(num(1)), num(1), num(1)))
    assert run(fn("array_filter", num(1), text("t"), num(1))) is None
    assert run(fn("array_transform", arr(num(1)), text("t"), text("i"), var("t"))) == arr(num(1))
    assert run(fn("array_transform", arr(num(1)), text("t"), text("i"), ref("missing"))) == (
        arr({"nullValue": None})
    )
    assert run(
        fn("array_transform", arr(num(1)), text("t"), text("i"), fn("add", var("t"), num(1)))
    ) == arr(num(2))


def test_unknown_and_search_functions_are_refused() -> None:
    with pytest.raises(Refused):
        run(fn("no_such_function"))
    with pytest.raises(Refused):
        run(fn("score"))
    with pytest.raises(Refused):
        run(fn("maximum", num(1)))
    with pytest.raises(Refused):
        run(fn("x", *[num(i) for i in range(51)]))


def test_the_named_functions_read_the_document_name() -> None:
    assert run(fn("document_id")) == text("x")
    assert run(fn("collection_id")) == text("c")


# Scalar functions.


def test_the_map_functions_give_none_for_absent_or_wrong_arguments() -> None:
    assert EXTRA["map_set"]([None, text("k"), num(1)]) is None
    assert EXTRA["map_set"]([mapped(), num(1), num(1)]) is None
    assert EXTRA["map_set"]([mapped(a=num(1)), text("a"), None]) == mapped()
    assert EXTRA["map_remove"]([None, text("a")]) is None
    assert EXTRA["map_merge"]([mapped(), num(1)]) is None
    assert EXTRA["map_entries"]([None]) is None


def test_the_array_functions_give_none_for_absent_or_bad_counts() -> None:
    assert EXTRA["array_first"]([arr()]) is None
    assert EXTRA["array_last"]([arr()]) is None
    assert EXTRA["array_first_n"]([arr(num(1)), num(-1)]) is None
    assert EXTRA["array_last_n"]([arr(num(1)), num(0)]) == arr()
    assert EXTRA["array_last_n"]([None, num(1)]) is None
    assert EXTRA["array_slice"]([arr(num(1)), num(-1), num(1)]) is None
    assert EXTRA["array_index_of"]([None, num(1)]) is None
    assert EXTRA["array_index_of"]([arr(num(1)), None]) is None


def test_the_string_and_regex_functions_give_none_or_refuse() -> None:
    assert EXTRA["split"]([text("a"), text("")]) is None
    assert EXTRA["split"]([num(1), text("-")]) is None
    assert EXTRA["string_index_of"]([None, text("a")]) is None
    assert EXTRA["regex_find"]([None, text("a")]) is None
    assert EXTRA["regex_find_all"]([text("a"), None]) is None
    with pytest.raises(Refused):
        EXTRA["regex_find"]([text("a"), text("a" * 1001)])
    with pytest.raises(Refused):
        EXTRA["regex_find"]([text("a"), text("(")])


def test_the_number_functions_give_none_for_absent_values() -> None:
    assert EXTRA["is_nan"]([None]) is None
    assert EXTRA["is_nan"]([{"doubleValue": math.nan}]) == {"booleanValue": True}
    assert EXTRA["storage_size"]([None]) is None
    assert 0 <= EXTRA["rand"]([])["doubleValue"] < 1


def test_the_timestamp_functions_handle_time_zones_units_and_parts() -> None:
    before = ts("1969-12-31T23:59:59.500000Z")
    assert EXTRA["timestamp_to_unix_seconds"]([before]) == num(-1)
    assert EXTRA["timestamp_to_unix_millis"]([None]) is None
    assert EXTRA["timestamp_trunc"]([None, text("day")]) is None
    assert EXTRA["timestamp_trunc"]([before, text("day"), text("UTC")]) == ts(
        "1969-12-31T00:00:00.000000Z"
    )
    assert EXTRA["timestamp_trunc"]([before, text("hour"), None]) == ts(
        "1969-12-31T23:00:00.000000Z"
    )
    with pytest.raises(Refused):
        EXTRA["timestamp_trunc"]([before, text("week"), text("UTC")])
    with pytest.raises(Refused):
        EXTRA["timestamp_trunc"]([before, text("day"), text("Asia/Tokyo")])
    assert EXTRA["timestamp_extract"]([None, text("year")]) is None
    assert EXTRA["timestamp_extract"]([before, text("millisecond")]) == num(500)
    assert EXTRA["timestamp_extract"]([before, text("microsecond")]) == num(500000)
    assert EXTRA["timestamp_extract"]([before, text("dayofweek")]) == num(4)
    assert EXTRA["timestamp_extract"]([before, text("dayofyear")]) == num(365)
    with pytest.raises(Refused):
        EXTRA["timestamp_extract"]([before, text("era")])
    assert EXTRA["timestamp_diff"]([None, before, text("day")]) is None
    later = ts("1970-01-01T00:00:00Z")
    assert EXTRA["timestamp_diff"]([before, later, text("second")]) == num(0)
    assert EXTRA["timestamp_diff"]([later, before, text("second")]) == num(0)
    assert EXTRA["timestamp_diff"]([later, before, text("millisecond")]) == num(500)
    with pytest.raises(Refused):
        EXTRA["timestamp_diff"]([later, before, text("week")])


# Vectors.


def test_the_vector_functions_refuse_different_lengths_and_give_none_for_absent() -> None:
    assert VEC["cosine_distance"]([None, arr(num(1))]) is None
    assert VEC["euclidean_distance"]([arr(num(1)), None]) is None
    assert VEC["dot_product"]([arr(text("a")), arr(num(1))]) is None
    assert VEC["vector_length"]([text("a")]) is None
    with pytest.raises(Refused):
        VEC["dot_product"]([arr(num(1)), arr(num(1), num(2))])
    assert VEC["cosine_distance"]([arr(num(0)), arr(num(3))])["doubleValue"] == 1.0


def test_distances_and_nearest() -> None:
    assert vector_of(arr(num(1), {"doubleValue": 2.5})) == [1.0, 2.5]
    assert vector_of(text("a")) is None
    assert distance("euclidean", [0.0], [3.0]) == 3.0
    assert distance("dot_product", [2.0], [3.0]) == -6.0
    with pytest.raises(Refused):
        distance("manhattan", [0.0], [0.0])
    with pytest.raises(Refused):
        nearest([], [0.0], "manhattan", None)
    entries = [
        ("a", arr(num(0), num(0))),
        ("b", arr(num(1))),
        ("c", None),
        ("d", arr(num(1), num(0))),
    ]
    found = nearest(entries, [1.0, 0.0], "euclidean", 1)
    assert [item for _, item in found] == ["d"]


# Stages.


def test_the_sample_stage_refuses_bad_modes_and_counts() -> None:
    items = [stages.Item(None, {}, None)]
    assert stages.sample(items, [num(5), text("documents")]) == items
    with pytest.raises(Refused):
        stages.sample(items, [num(1)])
    with pytest.raises(Refused):
        stages.sample(items, [num(-1), text("documents")])
    with pytest.raises(Refused):
        stages.sample(items, [{"doubleValue": 101.0}, text("percent")])
    with pytest.raises(Refused):
        stages.sample(items, [num(1), text("rows")])


def test_the_let_unnest_and_find_nearest_stages_refuse_bad_arguments() -> None:
    items = [stages.Item(None, {"a": arr(num(1), num(2))}, None)]
    with pytest.raises(Refused):
        stages.let(items, [])
    with pytest.raises(Refused):
        stages.unnest(items, [ref("a")], {})
    with pytest.raises(Refused):
        stages.unnest(items, [ref("a"), num(1)], {})
    with pytest.raises(Refused):
        stages.unnest(items, [ref("a"), ref("b")], {"index_field": num(1)})
    out = stages.unnest(items, [ref("a"), ref("b")], {"index_field": ref("i")})
    assert [item.fields["b"] for item in out] == [num(1), num(2)]
    assert [item.fields["i"] for item in out] == [num(0), num(1)]
    with pytest.raises(Refused):
        stages.find_nearest(items, [ref("a"), arr(num(1))], {})
    with pytest.raises(Refused):
        stages.find_nearest(items, [ref("a"), arr(num(1)), text("manhattan")], {})
    with pytest.raises(Refused):
        stages.find_nearest(items, [ref("a"), arr(num(1)), text("cosine")], {"limit": num(-1)})
    with pytest.raises(Refused):
        stages.find_nearest(
            items, [ref("a"), arr(num(1)), text("cosine")], {"distance_field": num(1)}
        )
    with pytest.raises(Refused):
        stages.find_nearest(items, [ref("a"), text("x"), text("cosine")], {})


def test_the_write_plans_refuse_a_union_and_keep_items_without_a_row() -> None:
    items = [stages.Item(None, {}, None)]
    with pytest.raises(Refused):
        stages.plan_delete(items, None)
    with pytest.raises(Refused):
        stages.plan_update(items, [mapped(a=num(1))], NOW, None)
    plans: list[stages.Plan] = []
    assert stages.plan_update(items, [mapped(a=num(1))], NOW, plans) == items
    with pytest.raises(Refused):
        stages.plan_update(items, [], NOW, plans)
    assert plans == []


async def test_the_union_and_subcollection_stages_check_their_arguments() -> None:
    with pytest.raises(Refused):
        await stages.union([], [], None)
    with pytest.raises(Refused):
        await stages.subcollection(None, "d", [], [num(1)])
    with pytest.raises(Refused):
        await stages.subcollection(None, "d", [], [text("/")])


def test_the_literal_documents_are_stored_and_a_field_name_is_checked() -> None:
    out = stages.literals([mapped(a=num(1))], NOW)
    assert out[0].fields == {"a": num(1)}
    with pytest.raises(Refused):
        stages.literals([mapped(**{"a.b": num(1)})], NOW)


# Backups.


def test_a_retention_is_more_than_zero_and_at_most_fourteen_weeks() -> None:
    assert backup.parse_retention("604800s").total_seconds() == 604800
    assert backup.parse_retention("1.5s").total_seconds() == 1.5
    assert backup.parse_retention("8467200s").days == 98
    for bad in ("0s", "8467201s", "abc", None, "1.1234567891s"):
        with pytest.raises(Refused):
            backup.parse_retention(bad)


def test_a_schedule_has_one_recurrence_and_a_day_for_a_weekly_one() -> None:
    assert backup._recurrence({"dailyRecurrence": {}}) == ("daily", {"dailyRecurrence": {}})
    assert backup._recurrence({"weeklyRecurrence": {"day": "MONDAY"}})[0] == "weekly"
    for bad in (
        {},
        {"dailyRecurrence": {}, "weeklyRecurrence": {"day": "MONDAY"}},
        {"weeklyRecurrence": {"day": "ONDAY"}},
        {"weeklyRecurrence": None},
    ):
        with pytest.raises(Refused):
            backup._recurrence(bad)
