"""Firestore pipelines through the HTTP door: the stages and functions added last (sample, let,
unnest, find_nearest, union, subcollection, the array and map functions, timestamps, vectors), and
each refusal of a stage or function this server does not run."""

from .data_google_support import DB, DOCS, Google, google, google_on  # noqa: F401
from .test_data_google_pipeline import USERS, fn, mapped, names, num, order, ref, run, seed, text

VECS = f"{DOCS}/vecs"


def arr(*values: dict) -> dict:
    return {"arrayValue": {"values": list(values)}}


def var(name: str) -> dict:
    return {"variableReferenceValue": name}


def dbl(value: float) -> dict:
    return {"doubleValue": value}


def ts(text_value: str) -> dict:
    return {"timestampValue": text_value}


async def calc(google: Google, expr: dict) -> dict | None:
    """The value of one expression over one literal document."""
    rows = await run(
        google,
        [
            {"name": "literals", "args": [mapped(k=num(0))]},
            {"name": "select", "args": [mapped(out=expr)]},
        ],
    )
    return rows[0]["fields"].get("out")


async def test_literals_let_and_a_where_on_a_variable(google: Google) -> None:
    rows = await run(
        google,
        [
            {"name": "literals", "args": [mapped(a=num(2)), mapped(a=num(5))]},
            {"name": "let", "args": [mapped(d=fn("multiply", ref("a"), num(2)))]},
            {"name": "where", "args": [fn("greater_than", var("d"), num(5))]},
        ],
    )
    assert [row["fields"]["a"] for row in rows] == [num(5)]


async def test_sample_by_count_and_by_percent(google: Google) -> None:
    await seed(google)
    by_count = await run(
        google,
        [
            {"name": "collection", "args": [{"referenceValue": "/users"}]},
            {"name": "sample", "args": [num(2), text("documents")]},
        ],
    )
    assert len(by_count) == 2
    all_rows = await run(
        google,
        [
            {"name": "collection", "args": [{"referenceValue": "/users"}]},
            {"name": "sample", "args": [{"doubleValue": 100.0}, text("percent")]},
        ],
    )
    assert len(all_rows) == 4
    none = await run(
        google,
        [
            {"name": "collection", "args": [{"referenceValue": "/users"}]},
            {"name": "sample", "args": [{"doubleValue": 0.0}, text("percent")]},
        ],
    )
    assert none == []


async def test_unnest_keeps_the_arrays_and_drops_the_rest(google: Google) -> None:
    await seed(google)
    rows = await run(
        google,
        [
            {"name": "collection", "args": [{"referenceValue": "/users"}]},
            {
                "name": "unnest",
                "args": [ref("tags"), {"fieldReferenceValue": "tag"}],
                "options": {"index_field": {"fieldReferenceValue": "at"}},
            },
        ],
    )
    assert len(rows) == 1
    assert rows[0]["fields"]["tag"] == text("x")
    assert rows[0]["fields"]["at"] == num(0)


async def test_union_joins_two_pipelines(google: Google) -> None:
    await seed(google)
    other = {
        "pipelineValue": {
            "stages": [
                {"name": "collection", "args": [{"referenceValue": "/pets"}]},
            ]
        }
    }
    rows = await run(
        google,
        [
            {"name": "collection", "args": [{"referenceValue": "/users"}]},
            {"name": "union", "args": [other]},
        ],
    )
    assert len(rows) == 5


async def test_subcollection_of_a_document(google: Google) -> None:
    await seed(google)
    await google.ok("POST", f"/v1/{USERS}/p1/pets", {"fields": {"n": num(1)}}, "documentId=rex")
    rows = await run(
        google,
        [
            {"name": "documents", "args": [{"referenceValue": f"{USERS}/p1"}]},
            {"name": "subcollection", "args": [text("pets")]},
        ],
    )
    assert names(rows) == ["rex"]


async def test_find_nearest_orders_by_distance(google: Google) -> None:
    for doc_id, values in {"a": [1.0, 0.0], "b": [0.0, 1.0], "c": [1.0, 1.0]}.items():
        await google.ok(
            "POST",
            f"/v1/{VECS}",
            {"fields": {"v": arr(*[dbl(x) for x in values])}},
            f"documentId={doc_id}",
        )
    rows = await run(
        google,
        [
            {"name": "collection", "args": [{"referenceValue": "/vecs"}]},
            {
                "name": "find_nearest",
                "args": [ref("v"), arr(dbl(1.0), dbl(0.0)), text("euclidean")],
                "options": {"limit": num(2), "distance_field": ref("dist")},
            },
        ],
    )
    assert [row["name"].rsplit("/", 1)[1] for row in rows] == ["a", "c"]
    assert rows[0]["fields"]["dist"] == dbl(0.0)


async def test_find_nearest_cosine_and_dot_product(google: Google) -> None:
    await google.ok(
        "POST", f"/v1/{VECS}", {"fields": {"v": arr(dbl(1.0), dbl(0.0))}}, "documentId=a"
    )
    for measure in ("cosine", "dot_product"):
        rows = await run(
            google,
            [
                {"name": "collection", "args": [{"referenceValue": "/vecs"}]},
                {
                    "name": "find_nearest",
                    "args": [ref("v"), arr(dbl(1.0), dbl(0.0)), text(measure)],
                },
            ],
        )
        assert names(rows) == ["a"]


async def test_the_array_and_map_functions(google: Google) -> None:
    nums = arr(num(1), num(2), num(3))
    assert await calc(google, fn("array_first", nums)) == num(1)
    assert await calc(google, fn("array_last", nums)) == num(3)
    assert await calc(google, fn("array_first_n", nums, num(2))) == arr(num(1), num(2))
    assert await calc(google, fn("array_last_n", nums, num(2))) == arr(num(2), num(3))
    assert await calc(google, fn("array_slice", nums, num(1), num(2))) == arr(num(2), num(3))
    assert await calc(google, fn("array_index_of", nums, num(3))) == num(2)
    assert await calc(google, fn("array_index_of", nums, num(9))) == num(-1)
    assert await calc(google, fn("array_index_of_all", arr(num(1), num(1)), num(1))) == arr(
        num(0), num(1)
    )
    assert await calc(google, fn("map_set", mapped(a=num(1)), text("b"), num(2))) == mapped(
        a=num(1), b=num(2)
    )
    assert await calc(google, fn("map_remove", mapped(a=num(1)), text("a"))) == mapped()
    assert await calc(google, fn("map_merge", mapped(a=num(1)), mapped(a=num(3)))) == mapped(
        a=num(3)
    )
    entries = await calc(google, fn("map_entries", mapped(a=num(1))))
    assert entries == arr(mapped(k=text("a"), v=num(1)))


async def test_the_string_and_regex_functions(google: Google) -> None:
    assert await calc(google, fn("split", text("a-b-c"), text("-"))) == arr(
        text("a"), text("b"), text("c")
    )
    assert await calc(google, fn("string_index_of", text("abc"), text("c"))) == num(2)
    assert await calc(google, fn("regex_find", text("x@y.com"), text("@[a-z.]+"))) == text("@y.com")
    assert await calc(google, fn("regex_find", text("none"), text("@"))) is None
    assert await calc(google, fn("regex_find_all", text("@a @b"), text("@[a-z]"))) == arr(
        text("@a"), text("@b")
    )


async def test_switch_is_nan_and_storage_size(google: Google) -> None:
    switched = fn(
        "switch_on",
        fn("equal", num(1), num(2)),
        text("a"),
        fn("equal", num(2), num(2)),
        text("b"),
        text("default"),
    )
    assert await calc(google, switched) == text("b")
    none_true = fn("switch_on", fn("equal", num(1), num(2)), text("a"), text("default"))
    assert await calc(google, none_true) == text("default")
    assert await calc(google, fn("is_nan", num(1))) == {"booleanValue": False}
    size = await calc(google, fn("storage_size", text("abc")))
    assert size is not None
    assert int(size["integerValue"]) > 0


async def test_the_timestamp_functions(google: Google) -> None:
    ten = ts("1970-01-01T00:00:10.500000Z")
    assert await calc(google, fn("timestamp_to_unix_seconds", ten)) == num(10)
    assert await calc(google, fn("timestamp_to_unix_millis", ten)) == num(10500)
    assert await calc(google, fn("timestamp_trunc", ten, text("second"))) == ts(
        "1970-01-01T00:00:10.000000Z"
    )
    assert await calc(google, fn("timestamp_extract", ten, text("year"))) == num(1970)
    later = ts("1970-01-01T00:01:10.500000Z")
    assert await calc(google, fn("timestamp_diff", later, ten, text("second"))) == num(60)


async def test_the_vector_functions(google: Google) -> None:
    left, right = arr(dbl(1.0), dbl(0.0)), arr(dbl(0.0), dbl(1.0))
    assert await calc(google, fn("cosine_distance", left, right)) == dbl(1.0)
    assert await calc(google, fn("euclidean_distance", left, right)) == dbl(2**0.5)
    assert await calc(google, fn("dot_product", left, right)) == dbl(0.0)
    assert await calc(google, fn("vector_length", left)) == num(2)


async def test_the_clock_random_and_array_lambdas(google: Google) -> None:
    now = await calc(google, fn("current_timestamp"))
    assert now is not None
    assert "timestampValue" in now
    random_value = await calc(google, fn("rand"))
    assert random_value is not None
    assert 0 <= random_value["doubleValue"] < 1
    document = await calc(google, fn("current_document"))
    assert document == mapped(k=num(0))
    kept = await calc(
        google,
        fn(
            "array_filter",
            arr(num(1), num(2), num(3)),
            text("t"),
            fn("greater_than", var("t"), num(1)),
        ),
    )
    assert kept == arr(num(2), num(3))
    shifted = await calc(
        google,
        fn(
            "array_transform",
            arr(num(10), num(20)),
            text("t"),
            text("i"),
            fn("add", var("t"), var("i")),
        ),
    )
    assert shifted == arr(num(10), num(21))


async def test_the_refusals_of_this_server(google: Google) -> None:
    """Search and geo stages and functions, unknown names, bad arguments, and a variable used
    before it is bound: each gives the cloud's error and a sentence."""
    assert (
        await google.refused(
            "POST",
            f"/v1/{DB}/documents:executePipeline",
            {
                "structuredPipeline": {
                    "pipeline": {
                        "stages": [
                            {"name": "collection", "args": [{"referenceValue": "/users"}]},
                            {"name": "search", "options": {}},
                        ]
                    }
                }
            },
        )
        == "UNIMPLEMENTED"
    )
    assert (
        await google.refused(
            "POST",
            f"/v1/{DB}/documents:executePipeline",
            {
                "structuredPipeline": {
                    "pipeline": {
                        "stages": [
                            {"name": "literals", "args": [mapped(k=num(0))]},
                            {"name": "select", "args": [mapped(out=fn("geo_distance", ref("k")))]},
                        ]
                    }
                }
            },
        )
        == "UNIMPLEMENTED"
    )
    zone = fn("timestamp_trunc", ts("1970-01-01T00:00:00Z"), text("day"), text("Europe/Paris"))
    assert (
        await google.refused(
            "POST",
            f"/v1/{DB}/documents:executePipeline",
            {
                "structuredPipeline": {
                    "pipeline": {
                        "stages": [
                            {"name": "literals", "args": [mapped(k=num(0))]},
                            {"name": "select", "args": [mapped(out=zone)]},
                        ]
                    }
                }
            },
        )
        == "UNIMPLEMENTED"
    )
    for expr in (
        fn("regex_find", text("a"), text("[")),
        fn("timestamp_trunc", ts("1970-01-01T00:00:00Z"), text("week")),
        var("unbound"),
    ):
        assert (
            await google.refused(
                "POST",
                f"/v1/{DB}/documents:executePipeline",
                {
                    "structuredPipeline": {
                        "pipeline": {
                            "stages": [
                                {"name": "literals", "args": [mapped(k=num(0))]},
                                {"name": "select", "args": [mapped(out=expr)]},
                            ]
                        }
                    }
                },
            )
            == "INVALID_ARGUMENT"
        )
    assert (
        await google.refused(
            "POST",
            f"/v1/{DB}/documents:executePipeline",
            {
                "structuredPipeline": {
                    "pipeline": {
                        "stages": [
                            {"name": "collection", "args": [{"referenceValue": "/users"}]},
                            {"name": "literals", "args": [mapped(k=num(0))]},
                        ]
                    }
                }
            },
        )
        == "INVALID_ARGUMENT"
    )
    assert (
        await google.refused(
            "POST",
            f"/v1/{DB}/documents:executePipeline",
            {
                "structuredPipeline": {
                    "pipeline": {
                        "stages": [
                            {"name": "literals", "args": [mapped(k=num(0))]},
                            {"name": "define", "args": []},
                        ]
                    }
                }
            },
        )
        == "UNIMPLEMENTED"
    )


async def test_order_and_sort_still_work_beside_the_new_stages(google: Google) -> None:
    await seed(google)
    rows = await run(
        google,
        [
            {"name": "collection", "args": [{"referenceValue": "/users"}]},
            {"name": "sort", "args": [order("n", "descending")]},
            {"name": "limit", "args": [num(1)]},
        ],
    )
    assert names(rows) == ["p4"]
