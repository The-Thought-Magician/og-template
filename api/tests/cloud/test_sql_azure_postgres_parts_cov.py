"""The children of an Azure Postgres server through the server's door: databases, configurations
(parameters) and on-demand backups. Each one is checked by what the container runs and by the
answer Azure's client reads.
"""

import httpx
import pytest

from app.cloud.sql import azure_sizes as sizes

from .test_sql_azure_engine_cov import fail_every_command
from .test_sql_azure_servers import (  # noqa: F401  (the fixtures and helpers of the server tests)
    PG,
    PG_VERSION,
    Setup,
    auth_header,
    azure,
    create_server,
    driver,
)


async def put_database(
    azure: Setup, name: str, body: dict[str, object] | None = None
) -> httpx.Response:
    return await azure.http.put(
        f"{PG}/app-db/databases/{name}?{PG_VERSION}",
        json=body or {"properties": {}},
        headers=auth_header(azure),
    )


async def test_the_databases_of_a_server_are_listed_by_name(azure: Setup) -> None:
    await create_server(azure)
    await put_database(azure, "shop")
    await put_database(azure, "blog")
    listed = await azure.http.get(f"{PG}/app-db/databases?{PG_VERSION}", headers=auth_header(azure))
    assert [item["name"] for item in listed.json()["value"]] == ["blog", "shop"]
    one = await azure.http.get(
        f"{PG}/app-db/databases/shop?{PG_VERSION}", headers=auth_header(azure)
    )
    assert one.status_code == 200
    assert one.json()["properties"]["charset"] == "UTF8"


async def test_a_database_that_is_not_there_is_not_found(azure: Setup) -> None:
    await create_server(azure)
    response = await azure.http.get(
        f"{PG}/app-db/databases/ghost?{PG_VERSION}", headers=auth_header(azure)
    )
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "ResourceNotFound"


async def test_a_database_put_twice_is_created_once_and_answers_ok_the_second_time(
    azure: Setup,
) -> None:
    await create_server(azure)
    first = await put_database(azure, "shop")
    assert first.status_code == 201
    second = await put_database(azure, "shop")
    assert second.status_code == 200
    creates = [argv for argv in azure.driver.execs if argv[0] == "createdb"]
    assert len(creates) == 1


@pytest.mark.parametrize(
    ("properties", "name", "code"),
    [
        ({"charset": "LATIN1"}, "shop", "NotSupported"),
        ({"collation": "C"}, "shop", "NotSupported"),
        ({}, "postgres", "InvalidParameter"),
        ({}, "bad name", "InvalidResourceName"),
    ],
)
async def test_a_database_with_a_charset_collation_or_name_the_server_lacks_is_refused(
    azure: Setup, properties: dict[str, str], name: str, code: str
) -> None:
    await create_server(azure)
    response = await put_database(azure, name, {"properties": properties})
    assert response.status_code == 400
    assert response.json()["error"]["code"] == code
    assert not any(argv[0] == "createdb" for argv in azure.driver.execs)


async def test_a_database_is_dropped_and_then_is_not_found(azure: Setup) -> None:
    await create_server(azure)
    await put_database(azure, "shop")
    dropped = await azure.http.delete(
        f"{PG}/app-db/databases/shop?{PG_VERSION}", headers=auth_header(azure)
    )
    assert dropped.status_code == 200
    assert ["dropdb", "-U", "app_admin", "shop"] in azure.driver.execs
    gone = await azure.http.get(
        f"{PG}/app-db/databases/shop?{PG_VERSION}", headers=auth_header(azure)
    )
    assert gone.status_code == 404


async def test_a_database_cannot_be_made_or_dropped_while_the_server_is_stopped(
    azure: Setup,
) -> None:
    await create_server(azure)
    await put_database(azure, "shop")
    await azure.http.post(f"{PG}/app-db/stop?{PG_VERSION}", headers=auth_header(azure))
    made = await put_database(azure, "blog")
    assert made.status_code == 400
    assert made.json()["error"]["code"] == "NotSupported"
    dropped = await azure.http.delete(
        f"{PG}/app-db/databases/shop?{PG_VERSION}", headers=auth_header(azure)
    )
    assert dropped.status_code == 400


async def test_a_database_call_of_another_method_is_refused(azure: Setup) -> None:
    await create_server(azure)
    response = await azure.http.patch(
        f"{PG}/app-db/databases/shop?{PG_VERSION}", json={}, headers=auth_header(azure)
    )
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "NotSupported"


async def test_a_child_of_a_server_that_is_not_there_is_not_found(azure: Setup) -> None:
    response = await azure.http.put(
        f"{PG}/ghost/databases/shop?{PG_VERSION}", json={}, headers=auth_header(azure)
    )
    assert response.status_code == 404


@pytest.mark.parametrize(
    "path",
    ["databases/shop/extra/more", "databases/shop/start"],
)
async def test_a_child_address_with_more_words_than_a_child_is_refused(
    azure: Setup, path: str
) -> None:
    await create_server(azure)
    response = await azure.http.post(
        f"{PG}/app-db/{path}?{PG_VERSION}", json={}, headers=auth_header(azure)
    )
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "NotSupported"


async def test_the_configurations_list_every_parameter_with_its_default_or_its_value(
    azure: Setup,
) -> None:
    await create_server(azure)
    changed = await azure.http.put(
        f"{PG}/app-db/configurations/max_connections?{PG_VERSION}",
        json={"properties": {"value": "200"}},
        headers=auth_header(azure),
    )
    assert changed.status_code == 200
    listed = await azure.http.get(
        f"{PG}/app-db/configurations?{PG_VERSION}", headers=auth_header(azure)
    )
    assert listed.status_code == 200
    items = {item["name"]: item["properties"] for item in listed.json()["value"]}
    assert set(items) == set(sizes.POSTGRES_PARAMETERS)
    assert items["max_connections"]["value"] == "200"
    assert items["max_connections"]["source"] == "user-override"
    assert items["work_mem"]["value"] == "4096"
    assert items["work_mem"]["source"] == "system-default"


async def test_a_configuration_shows_its_default_until_it_is_set_and_then_its_new_value(
    azure: Setup,
) -> None:
    await create_server(azure)
    before = await azure.http.get(
        f"{PG}/app-db/configurations/max_connections?{PG_VERSION}", headers=auth_header(azure)
    )
    assert before.json()["properties"]["value"] == "100"
    assert before.json()["properties"]["source"] == "system-default"
    await azure.http.put(
        f"{PG}/app-db/configurations/max_connections?{PG_VERSION}",
        json={"properties": {"value": "200"}},
        headers=auth_header(azure),
    )
    patched = await azure.http.patch(
        f"{PG}/app-db/configurations/max_connections?{PG_VERSION}",
        json={"properties": {"value": "150"}},
        headers=auth_header(azure),
    )
    assert patched.status_code == 200
    assert patched.json()["properties"]["value"] == "150"
    assert "max_connections=150" in azure.driver.runs[-1].command


async def test_a_configuration_value_out_of_range_or_a_delete_is_refused(azure: Setup) -> None:
    await create_server(azure)
    too_big = await azure.http.put(
        f"{PG}/app-db/configurations/max_connections?{PG_VERSION}",
        json={"properties": {"value": "100000"}},
        headers=auth_header(azure),
    )
    assert too_big.status_code == 400
    assert too_big.json()["error"]["code"] == "InvalidParameter"
    deleted = await azure.http.delete(
        f"{PG}/app-db/configurations/max_connections?{PG_VERSION}", headers=auth_header(azure)
    )
    assert deleted.status_code == 400
    assert deleted.json()["error"]["code"] == "NotSupported"


async def test_a_stopped_server_takes_a_parameter_without_being_started(azure: Setup) -> None:
    await create_server(azure)
    await azure.http.post(f"{PG}/app-db/stop?{PG_VERSION}", headers=auth_header(azure))
    runs = len(azure.driver.runs)
    changed = await azure.http.put(
        f"{PG}/app-db/configurations/work_mem?{PG_VERSION}",
        json={"properties": {"value": "8192"}},
        headers=auth_header(azure),
    )
    assert changed.status_code == 200
    # The container is made again with the value, and it is stopped at once.
    assert len(azure.driver.runs) == runs + 1
    got = await azure.http.get(f"{PG}/app-db?{PG_VERSION}", headers=auth_header(azure))
    assert got.json()["properties"]["state"] == "Stopped"


async def test_a_parameter_of_a_server_that_failed_is_kept_with_no_container_to_restart(
    azure: Setup, monkeypatch: pytest.MonkeyPatch
) -> None:
    await create_server(azure)
    fail_every_command(monkeypatch, azure.driver)
    await azure.http.post(f"{PG}/app-db/restart?{PG_VERSION}", headers=auth_header(azure))
    runs = len(azure.driver.runs)
    changed = await azure.http.put(
        f"{PG}/app-db/configurations/work_mem?{PG_VERSION}",
        json={"properties": {"value": "8192"}},
        headers=auth_header(azure),
    )
    assert changed.status_code == 200
    assert len(azure.driver.runs) == runs, "no container is made for a server with none"


async def test_a_backup_is_read_back_with_its_time_and_a_missing_one_is_not_found(
    azure: Setup,
) -> None:
    await create_server(azure)
    await azure.http.put(
        f"{PG}/app-db/backups/nightly?{PG_VERSION}", json={}, headers=auth_header(azure)
    )
    got = await azure.http.get(
        f"{PG}/app-db/backups/nightly?{PG_VERSION}", headers=auth_header(azure)
    )
    assert got.status_code == 200
    assert got.json()["properties"]["source"] == "UserInitiated"
    assert got.json()["properties"]["backupType"] == "Full"
    assert got.json()["properties"]["completedTime"]
    missing = await azure.http.get(
        f"{PG}/app-db/backups/ghost?{PG_VERSION}", headers=auth_header(azure)
    )
    assert missing.status_code == 404


async def test_a_backup_cannot_be_taken_while_the_server_is_stopped_and_patch_is_refused(
    azure: Setup,
) -> None:
    await create_server(azure)
    await azure.http.post(f"{PG}/app-db/stop?{PG_VERSION}", headers=auth_header(azure))
    taken = await azure.http.put(
        f"{PG}/app-db/backups/nightly?{PG_VERSION}", json={}, headers=auth_header(azure)
    )
    assert taken.status_code == 400
    assert taken.json()["error"]["code"] == "NotSupported"
    patched = await azure.http.patch(
        f"{PG}/app-db/backups/nightly?{PG_VERSION}", json={}, headers=auth_header(azure)
    )
    assert patched.status_code == 400
    assert patched.json()["error"]["code"] == "NotSupported"
