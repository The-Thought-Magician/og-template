"""Cloud SQL users (Postgres roles) and databases, through the handlers on the test database.

The queries to the server are replaced by the recorder of the handler tests: each test checks
which statements the server would have run, and that a refused change ran none.
"""

import pytest

from app.cloud.call import Refused
from app.cloud.sql import google_sql as sql
from app.cloud.sql import google_sql_users as users

from .test_sql_google_handlers import (  # noqa: F401  (the fixtures and the helpers of the handler tests)
    FakeDriver,
    Site,
    act,
    creation,
    driver,
    make_running,
    queries,
    site,
)


async def test_users_are_listed_and_read_by_name(site: Site, driver: FakeDriver) -> None:
    await make_running(site)
    listed = await act(site, users.list_users, ("p", "db-1"), method="GET")
    assert listed["kind"] == "sql#usersList"
    assert [(item["name"], item["host"], item["type"]) for item in listed["items"]] == [
        ("postgres", "", "BUILT_IN")
    ]
    got = await act(site, users.get_user, ("p", "db-1", "postgres"), method="GET")
    assert got["name"] == "postgres"
    assert got["instance"] == "db-1"
    with pytest.raises(Refused) as missing:
        await act(site, users.get_user, ("p", "db-1", "ghost"), method="GET")
    assert missing.value.code == "NOT_FOUND"


async def test_users_need_an_instance_that_is_running(site: Site, driver: FakeDriver) -> None:
    await act(site, sql.insert, ("p",), body=creation())
    # The server does not answer, so the instance is still starting and has no users to show.
    driver.exit_code = 1
    with pytest.raises(Refused) as caught:
        await act(site, users.list_users, ("p", "db-1"), method="GET")
    assert caught.value.code == "FAILED_PRECONDITION"


async def test_a_user_with_another_host_or_type_is_refused_and_no_statement_runs(
    site: Site, driver: FakeDriver, queries: list[object]
) -> None:
    await make_running(site)
    with pytest.raises(Refused) as host:
        body = {"name": "app", "password": "pw", "host": "10.0.0.5"}
        await act(site, users.insert_user, ("p", "db-1"), body=body)
    assert host.value.code == "UNIMPLEMENTED"
    with pytest.raises(Refused) as kind:
        body = {"name": "app", "password": "pw", "type": "CLOUD_IAM_USER"}
        await act(site, users.insert_user, ("p", "db-1"), body=body)
    assert kind.value.code == "UNIMPLEMENTED"
    assert queries == []


async def test_a_user_with_host_percent_or_empty_is_made_and_listed(
    site: Site, driver: FakeDriver, queries: list[object]
) -> None:
    await make_running(site)
    await act(
        site,
        users.insert_user,
        ("p", "db-1"),
        body={"name": "app", "password": "pw", "host": "%"},
    )
    listed = await act(site, users.list_users, ("p", "db-1"), method="GET")
    assert [item["name"] for item in listed["items"]] == ["app", "postgres"]
    assert len(queries) == 1


async def test_a_user_password_is_changed_on_the_server_and_a_missing_user_is_not_found(
    site: Site, driver: FakeDriver, queries: list[object]
) -> None:
    await make_running(site)
    await act(site, users.insert_user, ("p", "db-1"), body={"name": "app", "password": "pw"})
    before = len(queries)
    op = await act(
        site,
        users.update_user,
        ("p", "db-1"),
        method="PUT",
        query={"name": "app"},
        body={"password": "new-pw"},
    )
    assert op["operationType"] == "UPDATE_USER"
    assert op["targetId"] == "app"
    assert len(queries) == before + 1
    with pytest.raises(Refused) as unnamed:
        await act(site, users.update_user, ("p", "db-1"), method="PUT", body={"password": "x"})
    assert unnamed.value.code == "INVALID_ARGUMENT"
    with pytest.raises(Refused) as ghost:
        await act(
            site,
            users.update_user,
            ("p", "db-1"),
            method="PUT",
            query={"name": "ghost"},
            body={"password": "x"},
        )
    assert ghost.value.code == "NOT_FOUND"
    assert len(queries) == before + 1


async def test_a_user_is_dropped_from_the_server_but_postgres_is_kept(
    site: Site, driver: FakeDriver, queries: list[object]
) -> None:
    await make_running(site)
    await act(site, users.insert_user, ("p", "db-1"), body={"name": "app", "password": "pw"})
    op = await act(site, users.delete_user, ("p", "db-1"), method="DELETE", query={"name": "app"})
    assert op["operationType"] == "DELETE_USER"
    with pytest.raises(Refused) as gone:
        await act(site, users.get_user, ("p", "db-1", "app"), method="GET")
    assert gone.value.code == "NOT_FOUND"
    with pytest.raises(Refused) as kept:
        await act(
            site, users.delete_user, ("p", "db-1"), method="DELETE", query={"name": "postgres"}
        )
    assert kept.value.code == "FAILED_PRECONDITION"
    with pytest.raises(Refused) as ghost:
        await act(site, users.delete_user, ("p", "db-1"), method="DELETE", query={"name": "ghost"})
    assert ghost.value.code == "NOT_FOUND"


async def test_databases_are_made_listed_and_read_with_their_collation(
    site: Site, driver: FakeDriver, queries: list[object]
) -> None:
    await make_running(site)
    shop = {"name": "shop", "collation": "en_US.utf8"}
    await act(site, users.insert_database, ("p", "db-1"), body=shop)
    await act(site, users.insert_database, ("p", "db-1"), body={"name": "plain"})
    listed = await act(site, users.list_databases, ("p", "db-1"), method="GET")
    by_name = {item["name"]: item for item in listed["items"]}
    assert sorted(by_name) == ["plain", "postgres", "shop"]
    assert by_name["shop"]["collation"] == "en_US.utf8"
    assert "collation" not in by_name["plain"]
    got = await act(site, users.get_database, ("p", "db-1", "shop"), method="GET")
    assert got["charset"] == "UTF8"
    assert got["instance"] == "db-1"
    with pytest.raises(Refused) as missing:
        await act(site, users.get_database, ("p", "db-1", "ghost"), method="GET")
    assert missing.value.code == "NOT_FOUND"


async def test_a_database_of_the_same_name_is_refused(
    site: Site, driver: FakeDriver, queries: list[object]
) -> None:
    await make_running(site)
    await act(site, users.insert_database, ("p", "db-1"), body={"name": "shop"})
    with pytest.raises(Refused) as caught:
        await act(site, users.insert_database, ("p", "db-1"), body={"name": "shop"})
    assert caught.value.code == "ALREADY_EXISTS"


async def test_a_database_keeps_its_charset_and_collation_and_a_change_of_either_is_refused(
    site: Site, driver: FakeDriver, queries: list[object]
) -> None:
    await make_running(site)
    await act(site, users.insert_database, ("p", "db-1"), body={"name": "shop"})
    for body in ({"charset": "LATIN1"}, {"collation": "C"}):
        with pytest.raises(Refused) as caught:
            await act(site, users.change_database, ("p", "db-1", "shop"), method="PATCH", body=body)
        assert caught.value.code == "UNIMPLEMENTED"
    same = {"name": "shop", "charset": "UTF8"}
    op = await act(site, users.change_database, ("p", "db-1", "shop"), method="PATCH", body=same)
    assert op["operationType"] == "UPDATE_DATABASE"
    with pytest.raises(Refused) as ghost:
        await act(site, users.change_database, ("p", "db-1", "ghost"), method="PATCH", body={})
    assert ghost.value.code == "NOT_FOUND"


async def test_a_database_is_dropped_but_postgres_is_kept(
    site: Site, driver: FakeDriver, queries: list[object]
) -> None:
    await make_running(site)
    await act(site, users.insert_database, ("p", "db-1"), body={"name": "shop"})
    op = await act(site, users.delete_database, ("p", "db-1", "shop"), method="DELETE")
    assert op["operationType"] == "DELETE_DATABASE"
    with pytest.raises(Refused) as gone:
        await act(site, users.get_database, ("p", "db-1", "shop"), method="GET")
    assert gone.value.code == "NOT_FOUND"
    with pytest.raises(Refused) as kept:
        await act(site, users.delete_database, ("p", "db-1", "postgres"), method="DELETE")
    assert kept.value.code == "FAILED_PRECONDITION"
    with pytest.raises(Refused) as ghost:
        await act(site, users.delete_database, ("p", "db-1", "ghost"), method="DELETE")
    assert ghost.value.code == "NOT_FOUND"
