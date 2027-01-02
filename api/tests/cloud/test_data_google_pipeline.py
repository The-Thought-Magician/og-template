"""Firestore pipelines through the HTTP door, on Postgres: each source and stage on real rows, and
the refusals of a pipeline that this server cannot run."""

from .data_google_support import DB, DOCS, Google, google, google_on  # noqa: F401

USERS = f"{DOCS}/users"


def num(value: int) -> dict:
    return {"integerValue": str(value)}


def text(value: str) -> dict:
    return {"stringValue": value}


def ref(path: str) -> dict:
    return {"fieldReferenceValue": path}


def fn(name: str, *args: dict) -> dict:
    return {"functionValue": {"name": name, "args": list(args)}}


def order(path: str, direction: str = "ascending") -> dict:
    return {
        "mapValue": {
            "fields": {
                "direction": text(direction),
                "expression": ref(path),
            }
        }
    }


def mapped(**fields: dict) -> dict:
    return {"mapValue": {"fields": fields}}


async def seed(google: Google) -> None:
    rows = {
        "p1": {"n": num(1), "kind": text("a"), "tags": {"arrayValue": {"values": [text("x")]}}},
        "p2": {"n": num(2), "kind": text("a")},
        "p3": {"n": num(3), "kind": text("b")},
        "p4": {"n": num(4), "kind": text("b"), "nested": mapped(inner=text("deep"))},
    }
    for doc_id, fields in rows.items():
        await google.ok("POST", f"/v1/{USERS}", {"fields": fields}, f"documentId={doc_id}")
    await google.ok("POST", f"/v1/{DOCS}/pets", {"fields": {"n": num(9)}}, "documentId=rex")


async def run(google: Google, stages: list[dict]) -> list[dict]:
    body = {"structuredPipeline": {"pipeline": {"stages": stages}}}
    answer = await google.ok("POST", f"/v1/{DB}/documents:executePipeline", body)
    return answer[0]["results"]


def names(results: list[dict]) -> list[str]:
    return sorted(row["name"].rsplit("/", 1)[1] for row in results if "name" in row)


async def test_collection_source_and_where(google: Google) -> None:
    await seed(google)
    results = await run(
        google,
        [
            {"name": "collection", "args": [{"referenceValue": "/users"}]},
            {"name": "where", "args": [fn("greater_than", ref("n"), num(2))]},
        ],
    )
    assert names(results) == ["p3", "p4"]
    assert all("createTime" in row and "updateTime" in row for row in results)


async def test_database_source_reads_every_collection(google: Google) -> None:
    await seed(google)
    results = await run(google, [{"name": "database", "args": []}])
    assert names(results) == ["p1", "p2", "p3", "p4", "rex"]


async def test_collection_group_source(google: Google) -> None:
    await seed(google)
    results = await run(
        google,
        [
            {
                "name": "collection_group",
                "args": [
                    {"referenceValue": ""},
                    text("users"),
                ],
            }
        ],
    )
    assert len(results) == 4


async def test_documents_source_reads_named_documents(google: Google) -> None:
    await seed(google)
    results = await run(
        google,
        [
            {
                "name": "documents",
                "args": [
                    {"referenceValue": f"{USERS}/p1"},
                    {"referenceValue": f"{USERS}/missing"},
                ],
            }
        ],
    )
    assert names(results) == ["p1"]


async def test_sort_offset_and_limit(google: Google) -> None:
    await seed(google)
    results = await run(
        google,
        [
            {"name": "collection", "args": [{"referenceValue": "/users"}]},
            {"name": "sort", "args": [order("n", "descending")]},
            {"name": "offset", "args": [num(1)]},
            {"name": "limit", "args": [num(2)]},
        ],
    )
    assert [row["fields"]["n"] for row in results] == [num(3), num(2)]


async def test_select_add_and_remove_fields(google: Google) -> None:
    await seed(google)
    base = [{"name": "collection", "args": [{"referenceValue": "/users"}]}]
    selected = await run(
        google,
        base
        + [
            {"name": "select", "args": [mapped(label=ref("kind"))]},
            {"name": "limit", "args": [num(1)]},
        ],
    )
    assert set(selected[0]["fields"]) == {"label"} and "name" not in selected[0]
    added = await run(
        google,
        base
        + [
            {"name": "add_fields", "args": [mapped(double=fn("multiply", ref("n"), num(2)))]},
            {"name": "where", "args": [fn("equal", ref("n"), num(3))]},
        ],
    )
    assert added[0]["fields"]["double"] == {"integerValue": "6"}
    removed = await run(
        google,
        base
        + [
            {"name": "remove_fields", "args": [ref("tags")]},
            {"name": "where", "args": [fn("equal", ref("n"), num(1))]},
        ],
    )
    assert "tags" not in removed[0]["fields"] and removed[0]["fields"]["kind"] == text("a")


async def test_aggregate_with_groups_and_no_groups(google: Google) -> None:
    await seed(google)
    grouped = await run(
        google,
        [
            {"name": "collection", "args": [{"referenceValue": "/users"}]},
            {
                "name": "aggregate",
                "args": [
                    mapped(total=fn("sum", ref("n")), count=fn("count")),
                    mapped(kind=ref("kind")),
                ],
            },
        ],
    )
    by_kind = {row["fields"]["kind"]["stringValue"]: row["fields"] for row in grouped}
    assert by_kind["a"]["total"] == num(3) and by_kind["a"]["count"] == num(2)
    assert by_kind["b"]["total"] == num(7)
    whole = await run(
        google,
        [
            {"name": "collection", "args": [{"referenceValue": "/nothing"}]},
            {"name": "aggregate", "args": [mapped(count=fn("count"))]},
        ],
    )
    assert whole[0]["fields"]["count"] == num(0)


async def test_distinct_and_replace_with(google: Google) -> None:
    await seed(google)
    distinct = await run(
        google,
        [
            {"name": "collection", "args": [{"referenceValue": "/users"}]},
            {"name": "distinct", "args": [mapped(k=ref("kind"))]},
        ],
    )
    assert sorted(row["fields"]["k"]["stringValue"] for row in distinct) == ["a", "b"]
    replaced = await run(
        google,
        [
            {"name": "collection", "args": [{"referenceValue": "/users"}]},
            {"name": "where", "args": [fn("exists", ref("nested"))]},
            {"name": "replace_with", "args": [ref("nested")]},
        ],
    )
    assert [row["fields"] for row in replaced] == [{"inner": text("deep")}]


async def test_logic_and_absent_values(google: Google) -> None:
    await seed(google)
    results = await run(
        google,
        [
            {"name": "collection", "args": [{"referenceValue": "/users"}]},
            {
                "name": "where",
                "args": [
                    fn(
                        "and",
                        fn("is_absent", ref("tags")),
                        fn(
                            "or",
                            fn("equal", ref("kind"), text("b")),
                            fn("less_than", ref("n"), num(0)),
                        ),
                    )
                ],
            },
        ],
    )
    assert names(results) == ["p3", "p4"]


async def test_pipeline_refusals(google: Google) -> None:
    base = [{"name": "collection", "args": [{"referenceValue": "/users"}]}]
    assert (
        await google.refused(
            "POST",
            f"/v1/{DB}/documents:executePipeline",
            {"structuredPipeline": {"pipeline": {"stages": [{"name": "where", "args": []}]}}},
        )
        == "INVALID_ARGUMENT"
    )
    assert (
        await google.refused(
            "POST",
            f"/v1/{DB}/documents:executePipeline",
            {"structuredPipeline": {"pipeline": {"stages": base + [base[0]]}}},
        )
        == "INVALID_ARGUMENT"
    )
    for name in ("sample", "union", "update", "find_nearest", "unnest"):
        assert (
            await google.refused(
                "POST",
                f"/v1/{DB}/documents:executePipeline",
                {
                    "structuredPipeline": {
                        "pipeline": {"stages": base + [{"name": name, "args": []}]}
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
                    "pipeline": {"stages": base + [{"name": "search", "args": []}]}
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
                    "pipeline": {"stages": base + [{"name": "nosuch", "args": []}]}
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
                        "stages": base + [{"name": "where", "args": [fn("geo_distance", ref("n"))]}]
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
            {"transaction": "abc", "structuredPipeline": {"pipeline": {"stages": base}}},
        )
        == "INVALID_ARGUMENT"
    )
    assert (
        await google.refused(
            "POST",
            f"/v1/{DB}/documents:executePipeline",
            {
                "structuredPipeline": {
                    "pipeline": {"stages": base + [{"name": "limit", "args": [num(-1)]}]}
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
                "readTime": "2026-01-01T00:00:00Z",
                "structuredPipeline": {"pipeline": {"stages": base}},
            },
        )
        == "FAILED_PRECONDITION"
    )
    assert (
        await google.refused(
            "POST",
            f"/v1/{DB}/documents:executePipeline",
            {
                "structuredPipeline": {
                    "pipeline": {
                        "stages": base
                        + [{"name": "aggregate", "args": [mapped(avg=fn("nosuch", ref("n")))]}]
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
            {"structuredPipeline": {"pipeline": {"stages": []}}},
        )
        == "INVALID_ARGUMENT"
    )
    assert (
        await google.refused(
            "POST",
            f"/v1/{DB}/documents:executePipeline",
            {
                "structuredPipeline": {
                    "pipeline": {"stages": base + [{"name": "where", "args": []}]}
                }
            },
        )
        == "INVALID_ARGUMENT"
    )
