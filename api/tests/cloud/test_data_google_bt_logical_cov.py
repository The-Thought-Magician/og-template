"""Bigtable's logical views through the HTTP door, on Postgres: a view needs a query and a valid ID,
one ID is one view, the page size and page token are checked, and a key with a name prefix lists
only the views that start with it."""

import pytest

from app.cloud.data import google_bt_logical as logical

from .data_google_support import Google, google, google_on, limited_google  # noqa: F401
from .test_data_google_bigtable_more import BASE, PROJECT

APP_INSTANCE = f"{PROJECT}/instances/app-instance"
VIEWS = f"{BASE}/{APP_INSTANCE}/logicalViews"


async def make_app_instance(google: Google) -> None:
    await google.ok(
        "POST",
        f"{BASE}/{PROJECT}/instances",
        {
            "instanceId": "app-instance",
            "instance": {"displayName": "app-instance"},
            "clusters": {"app-cluster": {"location": "us-central1-a", "serveNodes": 1}},
        },
        "",
    )
    await google.ok(
        "POST",
        f"{BASE}/{APP_INSTANCE}/tables",
        {"tableId": "t1", "table": {"columnFamilies": {"cf": {}}}},
    )


async def test_a_logical_view_without_a_query_is_refused(google: Google) -> None:
    await make_app_instance(google)
    assert await google.refused("POST", VIEWS, {}, "logicalViewId=lv") == "INVALID_ARGUMENT"


async def test_a_logical_view_ID_must_be_a_valid_name(google: Google) -> None:
    await make_app_instance(google)
    body = {"query": "SELECT _key AS k FROM t1"}
    assert await google.refused("POST", VIEWS, body, "logicalViewId=-bad") == "INVALID_ARGUMENT"


async def test_a_second_view_with_the_same_ID_is_refused(google: Google) -> None:
    await make_app_instance(google)
    body = {"query": "SELECT _key AS k FROM t1"}
    await google.ok("POST", VIEWS, body, "logicalViewId=lv")
    again = await google.refused("POST", VIEWS, body, "logicalViewId=lv")
    assert again == "ALREADY_EXISTS"


async def test_the_database_refuses_a_second_view_with_the_same_ID_when_two_race(
    google: Google, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The check before the insert can miss a view made at the same moment; the unique ID of the
    table still refuses the second one."""
    await make_app_instance(google)
    body = {"query": "SELECT _key AS k FROM t1"}
    await google.ok("POST", VIEWS, body, "logicalViewId=raced")

    async def nothing_taken(*_: object) -> bool:
        return False

    monkeypatch.setattr(logical, "taken", nothing_taken)
    again = await google.refused("POST", VIEWS, body, "logicalViewId=raced")
    assert again == "ALREADY_EXISTS"


async def test_a_page_size_below_one_and_a_made_up_page_token_are_refused(
    google: Google,
) -> None:
    await make_app_instance(google)
    assert await google.refused("GET", VIEWS, None, "pageSize=-1") == "INVALID_ARGUMENT"
    assert await google.refused("GET", VIEWS, None, "pageToken=%%%") == "INVALID_ARGUMENT"


async def test_a_key_with_a_name_prefix_lists_only_the_views_with_that_prefix(
    google: Google, limited_google: Google
) -> None:
    await make_app_instance(google)
    body = {"query": "SELECT _key AS k FROM t1"}
    await google.ok("POST", VIEWS, body, "logicalViewId=app-kept")
    await google.ok("POST", VIEWS, body, "logicalViewId=zz-other")
    listed = await limited_google.ok("GET", VIEWS)
    assert [view["name"].rsplit("/", 1)[1] for view in listed["logicalViews"]] == ["app-kept"]
