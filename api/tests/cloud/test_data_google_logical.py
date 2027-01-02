"""Bigtable's logical views through the HTTP door on Postgres: create, get, list (with pages),
update
with an etag, deletion protection, reads through SQL, and every refusal (a parameter, SELECT *, an
unnamed column, a missing table, a name taken by a table or a view, nesting past four levels, and a
name outside the key's prefix)."""

from urllib.parse import quote

from .data_google_support import Google, google, google_on, limited_google  # noqa: F401
from .test_data_google_sql import BASE, INSTANCE, make_world, run_query

VIEW = f"{INSTANCE}/logicalViews"


async def create_view(google: Google, view_id: str, query: str) -> None:
    await google.ok(
        "POST",
        f"{BASE}/{INSTANCE}/logicalViews",
        {"query": query},
        f"logicalViewId={view_id}",
    )


async def test_a_view_is_made_read_and_listed(google: Google) -> None:
    await make_world(google)
    await create_view(google, "v1", "SELECT _key AS k, cf['q'] AS val FROM t1")
    view = await google.ok("GET", f"{BASE}/{VIEW}/v1")
    assert view["name"] == f"{VIEW}/v1"
    assert view["query"].startswith("SELECT _key AS k")
    listed = await google.ok("GET", f"{BASE}/{VIEW}")
    assert [item["name"] for item in listed["logicalViews"]] == [f"{VIEW}/v1"]
    assert await run_query(google, "SELECT k, val FROM v1 WHERE val = 'v2'") == [[b"r2", b"v2"]]


async def test_a_view_filters_nulls_with_a_limit(google: Google) -> None:
    await make_world(google)
    await create_view(google, "v1", "SELECT _key AS k, cf['q'] AS val FROM t1")
    rows = await run_query(google, "SELECT k FROM v1 WHERE val IS NULL LIMIT 5")
    assert rows == [[b"r3"]]


async def test_pages_of_views_follow_their_tokens(google: Google) -> None:
    await make_world(google)
    for view_id in ("v1", "v2", "v3"):
        await create_view(google, view_id, "SELECT _key AS k FROM t1")
    first = await google.ok("GET", f"{BASE}/{VIEW}", None, "pageSize=2")
    assert [item["name"].rsplit("/", 1)[1] for item in first["logicalViews"]] == ["v1", "v2"]
    assert first["nextPageToken"]
    second = await google.ok(
        "GET", f"{BASE}/{VIEW}", None, f"pageSize=2&pageToken={quote(first['nextPageToken'])}"
    )
    assert [item["name"].rsplit("/", 1)[1] for item in second["logicalViews"]] == ["v3"]
    assert second["nextPageToken"] == ""


async def test_a_view_with_a_parameter_is_refused(google: Google) -> None:
    await make_world(google)
    status = await google.refused(
        "POST",
        f"{BASE}/{INSTANCE}/logicalViews",
        {
            "query": "SELECT _key AS k FROM t1 WHERE _key = @x",
        },
        "logicalViewId=v1",
    )
    assert status == "INVALID_ARGUMENT"


async def test_select_star_in_a_view_is_refused(google: Google) -> None:
    await make_world(google)
    status = await google.refused(
        "POST",
        f"{BASE}/{INSTANCE}/logicalViews",
        {
            "query": "SELECT * FROM t1",
        },
        "logicalViewId=v1",
    )
    assert status == "UNIMPLEMENTED"


async def test_an_unnamed_column_in_a_view_is_refused(google: Google) -> None:
    await make_world(google)
    status = await google.refused(
        "POST",
        f"{BASE}/{INSTANCE}/logicalViews",
        {
            "query": "SELECT _key, cf['q'] FROM t1",
        },
        "logicalViewId=v1",
    )
    assert status == "INVALID_ARGUMENT"


async def test_a_view_of_a_missing_table_is_not_found(google: Google) -> None:
    await make_world(google)
    status = await google.refused(
        "POST",
        f"{BASE}/{INSTANCE}/logicalViews",
        {
            "query": "SELECT _key AS k FROM nope",
        },
        "logicalViewId=v1",
    )
    assert status == "NOT_FOUND"


async def test_a_table_and_a_view_cannot_share_a_name(google: Google) -> None:
    await make_world(google)
    status = await google.refused(
        "POST",
        f"{BASE}/{INSTANCE}/logicalViews",
        {
            "query": "SELECT _key AS k FROM t1",
        },
        "logicalViewId=t1",
    )
    assert status == "ALREADY_EXISTS"
    await create_view(google, "v1", "SELECT _key AS k FROM t1")
    status = await google.refused(
        "POST",
        f"{BASE}/{INSTANCE}/tables",
        {
            "tableId": "v1",
            "table": {"columnFamilies": {"cf": {}}},
        },
    )
    assert status == "ALREADY_EXISTS"


async def test_a_view_over_views_stops_at_four_levels(google: Google) -> None:
    await make_world(google)
    await create_view(google, "v1", "SELECT _key AS k FROM t1")
    for level in range(2, 5):
        await create_view(google, f"v{level}", f"SELECT k AS k FROM v{level - 1}")
    status = await google.refused(
        "POST",
        f"{BASE}/{INSTANCE}/logicalViews",
        {
            "query": "SELECT k AS k FROM v4",
        },
        "logicalViewId=v5",
    )
    assert status == "INVALID_ARGUMENT"
    rows = await run_query(google, "SELECT k FROM v4 LIMIT 1")
    assert rows == [[b"r1"]]


async def test_an_update_needs_the_current_etag(google: Google) -> None:
    await make_world(google)
    await create_view(google, "v1", "SELECT _key AS k FROM t1")
    view = await google.ok("GET", f"{BASE}/{VIEW}/v1")
    name = f"{VIEW}/v1"
    status = await google.refused(
        "PATCH",
        f"{BASE}/{VIEW}/v1",
        {
            "name": name,
            "query": "SELECT _key AS k FROM t1 LIMIT 1",
            "etag": "stale",
        },
        "updateMask=query",
    )
    assert status == "ABORTED"
    updated = await google.ok(
        "PATCH",
        f"{BASE}/{VIEW}/v1",
        {
            "name": name,
            "query": "SELECT _key AS k FROM t1 LIMIT 1",
            "etag": view["etag"],
        },
        "updateMask=query",
    )
    assert updated["response"]["query"].endswith("LIMIT 1")
    assert await run_query(google, "SELECT k FROM v1") == [[b"r1"]]


async def test_deletion_protection_blocks_a_delete(google: Google) -> None:
    await make_world(google)
    await create_view(google, "v1", "SELECT _key AS k FROM t1")
    await google.ok(
        "PATCH",
        f"{BASE}/{VIEW}/v1",
        {
            "name": f"{VIEW}/v1",
            "deletionProtection": True,
        },
        "updateMask=deletionProtection",
    )
    status = await google.refused("DELETE", f"{BASE}/{VIEW}/v1")
    assert status == "FAILED_PRECONDITION"
    await google.ok(
        "PATCH",
        f"{BASE}/{VIEW}/v1",
        {
            "name": f"{VIEW}/v1",
            "deletionProtection": False,
        },
        "updateMask=deletionProtection",
    )
    await google.ok("DELETE", f"{BASE}/{VIEW}/v1")
    assert await google.refused("GET", f"{BASE}/{VIEW}/v1") == "NOT_FOUND"


async def test_a_view_outside_the_prefix_is_denied(google: Google, limited_google: Google) -> None:
    await make_world(google)
    status = await limited_google.refused(
        "POST",
        f"{BASE}/{INSTANCE}/logicalViews",
        {
            "query": "SELECT _key AS k FROM `app-x`",
        },
        "logicalViewId=v1",
    )
    assert status == "PERMISSION_DENIED"


async def test_a_view_of_a_table_outside_the_prefix_is_denied(
    google: Google, limited_google: Google
) -> None:
    """The view's name has the prefix, but its table does not: creation is refused."""
    await make_world(google)
    status = await limited_google.refused(
        "POST",
        f"{BASE}/{INSTANCE}/logicalViews",
        {
            "query": "SELECT _key AS k FROM t1",
        },
        "logicalViewId=app-v",
    )
    assert status == "PERMISSION_DENIED"


async def test_a_missing_view_is_not_found(google: Google) -> None:
    await make_world(google)
    assert await google.refused("GET", f"{BASE}/{VIEW}/v9") == "NOT_FOUND"
