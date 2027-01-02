"""Unit tests of Google's Firestore and Bigtable data calls that need no database: names, values,
filters, row filters, GC rules, the REST router, the error body, and the refusals.

The calls that read and write rows run against Postgres in tests/live/cloud_data_google.py.
"""

import asyncio
import json
from collections.abc import Callable, Coroutine

import pytest

from app.cloud.call import Refused
from app.cloud.data import google as rest
from app.cloud.data import google_bigtable as bigtable
from app.cloud.data import google_bt_cells as bc
from app.cloud.data import google_bt_filters as bf
from app.cloud.data import google_filter as gf
from app.cloud.data import google_firestore as firestore
from app.cloud.data import google_names as gn
from app.cloud.data import google_values as gv

DOC = "projects/p/databases/d/documents/users/u1"


def refused(fn: Callable[..., object], *args: object) -> Refused:
    with pytest.raises(Refused) as caught:
        fn(*args)
    return caught.value


def test_base64_round_trip_and_refusal() -> None:
    raw = b"\x00\xff"
    assert gv.b64(gv.b64_text(raw)) == raw
    assert refused(gv.b64, "!!!").code == "INVALID_ARGUMENT"
    assert refused(gv.b64, 5).code == "INVALID_ARGUMENT"


def test_time_keeps_microseconds_in_utc() -> None:
    moment = gv.micros_of("2026-01-02T03:04:05.1234567+01:00")
    assert moment.microsecond == 123456
    assert gv.time_text(moment) == "2026-01-02T02:04:05.123456Z"
    assert refused(gv.micros_of, "yesterday").code == "INVALID_ARGUMENT"


def test_stored_integer_is_text_and_range_checked() -> None:
    assert gv.stored({"integerValue": 7}) == {"integerValue": "7"}
    assert refused(gv.stored, {"integerValue": 2**63}).code == "INVALID_ARGUMENT"
    assert refused(gv.stored, {"integerValue": 1.5}).code == "INVALID_ARGUMENT"


def test_stored_needs_exactly_one_known_type() -> None:
    assert refused(gv.stored, {"integerValue": "1", "stringValue": "a"}).code == "INVALID_ARGUMENT"
    assert refused(gv.stored, {"functionValue": {}}).code == "INVALID_ARGUMENT"


def test_special_doubles_are_kept_as_text() -> None:
    assert gv.stored({"doubleValue": float("nan")}) == {"doubleValue": "NaN"}
    assert gv.stored({"doubleValue": float("inf")}) == {"doubleValue": "Infinity"}
    assert gv.stored({"doubleValue": "-Infinity"}) == {"doubleValue": "-Infinity"}


def test_field_names_are_checked() -> None:
    assert refused(gv.stored_fields, {"a.b": {"stringValue": "x"}}).code == "INVALID_ARGUMENT"
    assert refused(gv.stored_fields, {"": {"stringValue": "x"}}).code == "INVALID_ARGUMENT"


def test_nesting_depth_is_limited() -> None:
    deep: dict = {"stringValue": "x"}
    for _ in range(25):
        deep = {"mapValue": {"fields": {"a": deep}}}
    assert refused(gv.stored, deep).code == "INVALID_ARGUMENT"


def test_document_size_limit() -> None:
    big = {"stringValue": "x" * (gv.MAX_DOCUMENT_BYTES + 10)}
    assert refused(gv.check_size, DOC, {"a": big}).code == "INVALID_ARGUMENT"


def test_sort_order_follows_firestore_types() -> None:
    values = [
        {"stringValue": "a"},
        {"integerValue": "1"},
        {"nullValue": None},
        {"booleanValue": True},
    ]
    ordered = sorted(values, key=gv.sort_key)
    assert [next(iter(item)) for item in ordered] == [
        "nullValue",
        "booleanValue",
        "integerValue",
        "stringValue",
    ]


def test_integer_and_double_compare_as_numbers() -> None:
    assert gv.sort_key({"integerValue": "2"}) > gv.sort_key({"doubleValue": 1.5})
    assert gv.sort_key({"doubleValue": "NaN"}) < gv.sort_key({"integerValue": "-5"})


def test_document_names_are_checked() -> None:
    database, segments = gn.check_document_name(DOC)
    assert database == "projects/p/databases/d"
    assert segments == ["users", "u1"]
    assert refused(gn.check_document_name, "projects/p/databases/d/documents/users").code == (
        "INVALID_ARGUMENT"
    )
    assert refused(gn.check_collection_name, DOC).code == "INVALID_ARGUMENT"
    assert refused(gn.check_doc_id, "a/b").code == "INVALID_ARGUMENT"
    assert refused(gn.check_doc_id, "__x__").code == "INVALID_ARGUMENT"
    assert len(gn.auto_id()) == 20


def test_prefix_keys_only_see_their_names() -> None:
    gn.allowed("app-", "app-1")
    assert refused(gn.allowed, "app-", "other").code == "PERMISSION_DENIED"
    gn.allowed(None, "anything")


def test_field_path_keeps_quoted_dots() -> None:
    assert gf.field_path("a.`b.c`") == ["a", "b.c"]
    assert refused(gf.field_path, "a..b").code == "INVALID_ARGUMENT"
    assert refused(gf.field_path, "`open").code == "INVALID_ARGUMENT"


def test_equal_filter_and_missing_field() -> None:
    fields = {"n": {"integerValue": "3"}}
    tree = {
        "fieldFilter": {"field": {"fieldPath": "n"}, "op": "EQUAL", "value": {"integerValue": "3"}}
    }
    assert gf.matches(tree, fields, DOC) is True
    missing = {
        "fieldFilter": {
            "field": {"fieldPath": "gone"},
            "op": "EQUAL",
            "value": {"integerValue": "3"},
        }
    }
    assert gf.matches(missing, fields, DOC) is False


def test_inequality_only_matches_the_same_type() -> None:
    tree = {
        "fieldFilter": {
            "field": {"fieldPath": "s"},
            "op": "LESS_THAN",
            "value": {"integerValue": "5"},
        }
    }
    assert gf.matches(tree, {"s": {"stringValue": "1"}}, DOC) is False
    assert gf.matches(tree, {"s": {"integerValue": "1"}}, DOC) is True


def test_composite_in_and_unary_filters() -> None:
    fields = {"tag": {"stringValue": "a"}, "score": {"doubleValue": "NaN"}}
    tree = {
        "compositeFilter": {
            "op": "AND",
            "filters": [
                {
                    "fieldFilter": {
                        "field": {"fieldPath": "tag"},
                        "op": "IN",
                        "value": {"arrayValue": {"values": [{"stringValue": "a"}]}},
                    }
                },
                {"unaryFilter": {"field": {"fieldPath": "score"}, "op": "IS_NAN"}},
            ],
        }
    }
    assert gf.matches(tree, fields, DOC) is True
    assert (
        gf.matches(
            {"unaryFilter": {"field": {"fieldPath": "score"}, "op": "IS_NOT_NAN"}}, fields, DOC
        )
        is False
    )


def test_row_filter_chain_keeps_the_newest_cell() -> None:
    cells = bf.row_order(
        [
            bf.Cell("f", b"a", 2, b"x"),
            bf.Cell("f", b"a", 1, b"y"),
            bf.Cell("f", b"b", 3, b"z"),
        ]
    )
    flt = {
        "chain": {
            "filters": [
                {"columnQualifierRegexFilter": gv.b64_text(b"a")},
                {"cellsPerRowLimitFilter": 1},
            ]
        }
    }
    out = asyncio.run(bf.apply(flt, cells, b"row"))
    assert [(c.qualifier, c.ts) for c in out] == [(b"a", 2)]


def test_row_filter_holds_exactly_one_kind() -> None:
    assert refused_async(
        bf.apply, {"passAllFilter": True, "blockAllFilter": True}, [], b"r"
    ).code == ("INVALID_ARGUMENT")
    assert refused_async(bf.apply, {"sink": True}, [], b"r").code == "UNIMPLEMENTED"


def test_row_filter_condition_and_regex_limits() -> None:
    cells = [bf.Cell("f", b"q", 1, b"v")]
    flt = {
        "condition": {
            "predicateFilter": {"familyNameRegexFilter": "f"},
            "trueFilter": {"passAllFilter": True},
            "falseFilter": {"blockAllFilter": True},
        }
    }
    assert asyncio.run(bf.apply(flt, cells, b"r")) == cells
    assert refused_async(bf.apply, {"familyNameRegexFilter": "a" * 1001}, cells, b"r").code == (
        "INVALID_ARGUMENT"
    )


def test_regex_filters_match_the_whole_value_in_bytes_rules() -> None:
    cells = [
        bf.Cell("f", b"q", 1, b"ab"),
        bf.Cell("f", b"q", 2, b"a\nb"),
        bf.Cell("f", b"q", 3, b"\xe9"),
    ]
    whole = {"valueRegexFilter": gv.b64_text(b"a.*")}
    assert [c.ts for c in asyncio.run(bf.apply(whole, cells, b"r"))] == [1, 2]
    word = {"valueRegexFilter": gv.b64_text(rb"\w")}
    assert asyncio.run(bf.apply(word, cells, b"r")) == []


def test_regex_filter_refuses_a_nested_repeat_before_it_runs() -> None:
    cells = [bf.Cell("f", b"q", 1, b"v")]
    nested = {"columnQualifierRegexFilter": gv.b64_text(b"(a+)+b")}
    assert refused_async(bf.apply, nested, cells, b"r").code == "INVALID_ARGUMENT"
    lookahead = {"familyNameRegexFilter": "(?=f)f"}
    assert refused_async(bf.apply, lookahead, cells, b"r").code == "INVALID_ARGUMENT"


def test_gc_max_versions_keeps_the_newest() -> None:
    families = {"f": {"gcRule": {"maxNumVersions": 1}}}
    cells = [bf.Cell("f", b"q", 5, b""), bf.Cell("f", b"q", 4, b"")]
    assert [c.ts for c in bc.gc_filter(families, cells, 10)] == [5]


def test_gc_max_age_drops_old_cells() -> None:
    families = {"f": {"gcRule": {"maxAge": "1s"}}}
    cells = [bf.Cell("f", b"q", 9_500_000, b""), bf.Cell("f", b"q", 1_000, b"")]
    assert [c.ts for c in bc.gc_filter(families, cells, 10_000_000)] == [9_500_000]
    assert refused(bc.duration_micros, "soon").code == "INVALID_ARGUMENT"


def test_row_json_groups_families_and_columns() -> None:
    cells = [bf.Cell("b", b"q", 1, b"1"), bf.Cell("a", b"q", 2, b"2"), bf.Cell("a", b"r", 3, b"3")]
    row = bc.row_json(b"k", cells)
    assert [family["name"] for family in row["families"]] == ["a", "b"]
    assert len(row["families"][0]["columns"]) == 2


def test_router_reads_a_document_with_its_mask() -> None:
    route = rest.parse("GET", f"/v1/{DOC}", "mask.fieldPaths=a&mask.fieldPaths=b", b"")
    assert route.service == "firestore"
    assert route.method == "GetDocument"
    assert route.request["mask"]["fieldPaths"] == ["a", "b"]


def test_router_lists_a_collection_and_creates_in_it() -> None:
    parent = "projects/p/databases/d/documents/users/u1"
    listed = rest.parse("GET", f"/v1/{parent}/posts", "", b"")
    assert listed.method == "ListDocuments"
    assert listed.request["parent"] == parent
    assert listed.request["collectionId"] == "posts"
    created = rest.parse("POST", f"/v1/{parent}/posts", "documentId=p1", b'{"fields": {}}')
    assert created.method == "CreateDocument"
    assert created.request["documentId"] == "p1"


def test_router_verbs_take_the_database_or_the_parent() -> None:
    commit = rest.parse(
        "POST", "/v1/projects/p/databases/d/documents:commit", "", b'{"writes": []}'
    )
    assert commit.method == "Commit"
    assert commit.request["database"] == "projects/p/databases/d"
    query = rest.parse("POST", f"/v1/{DOC}:runQuery", "", b'{"structuredQuery": {}}')
    assert query.method == "RunQuery"
    assert query.request["parent"] == DOC


def test_router_reads_bigtable_rows() -> None:
    route = rest.parse("POST", "/v2/projects/p/instances/i/tables/t:readRows", "", b'{"rows": {}}')
    assert route.service == "bigtable"
    assert route.method == "ReadRows"
    assert route.request["tableName"] == "projects/p/instances/i/tables/t"
    admin = rest.parse("GET", "/v2/projects/p/instances/i/tables/t", "", b"")
    assert admin.service == "bigtableadmin"
    assert admin.request["name"] == "projects/p/instances/i/tables/t"


def test_router_refuses_unknown_and_bad_bodies() -> None:
    assert refused(rest.parse, "GET", "/v1/projects/p/databases/d/other/x", "", b"").status == 404
    assert refused(rest.parse, "GET", "/v2/projects/p/instances/i/nothing", "", b"").status == 404
    assert refused(
        rest.parse, "POST", "/v1/projects/p/databases/d/documents:commit", "", b"[1]"
    ).code == ("INVALID_ARGUMENT")
    assert refused(
        rest.parse, "POST", "/v1/projects/p/databases/d/documents:commit", "", b"{"
    ).code == ("INVALID_ARGUMENT")


def test_error_body_has_the_google_shape() -> None:
    response = rest.render(Refused("NOT_FOUND", "gone", 404), "req-1")
    body = json.loads(bytes(response.body))
    assert response.status_code == 404
    assert body["error"]["status"] == "NOT_FOUND"
    assert body["error"]["details"][0]["@type"].endswith("ErrorInfo")


def test_listen_and_pipelines_are_refused_with_a_sentence() -> None:
    error = refused_async(firestore.unary, None, None, "Listen", {})
    assert error.code == "UNIMPLEMENTED"
    assert refused_async(firestore.unary, None, None, "Write", {}).code == "UNIMPLEMENTED"
    assert refused_async(firestore.unary, None, None, "NoSuchCall", {}).code == "UNIMPLEMENTED"


def test_bigtable_out_of_scope_calls_are_refused() -> None:
    assert refused_async(bigtable.unary, None, None, "GetMaterializedView", {}).code == (
        "UNIMPLEMENTED"
    )
    assert refused_async(bigtable.unary, None, None, "CreateMaterializedView", {}).code == (
        "UNIMPLEMENTED"
    )
    assert refused_async(bigtable.unary, None, None, "NoSuchCall", {}).code == "UNIMPLEMENTED"


def refused_async(fn: Callable[..., Coroutine[object, object, object]], *args: object) -> Refused:
    with pytest.raises(Refused) as caught:
        asyncio.run(fn(*args))
    return caught.value
