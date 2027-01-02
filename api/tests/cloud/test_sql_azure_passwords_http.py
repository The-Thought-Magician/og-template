"""Azure Database for PostgreSQL over the server's own routes, with the fake driver of the server
tests.

An administrator password reaches the psql script only in the container's environment. A server
whose new container does not start is kept in state `Failed` with its data volume, and the call
still
answers. Every refusal here has a test. Written, not run.
"""

from typing import NoReturn

from app.cloud.call import Refused

from .test_sql_azure_servers import (  # noqa: F401  (the fixtures and the helpers of the server tests)
    PG,
    PG_VERSION,
    Setup,
    auth_header,
    azure,
    create_server,
    driver,
)

NEW_PASSWORD = "Good-pass2"


async def test_a_new_admin_password_goes_in_the_environment_of_the_script(azure: Setup) -> None:
    await create_server(azure)
    before = len(azure.driver.envs)
    changed = await azure.http.patch(
        f"{PG}/app-db?{PG_VERSION}",
        json={"properties": {"administratorLoginPassword": NEW_PASSWORD}},
        headers=auth_header(azure),
    )
    assert changed.status_code < 300, changed.text
    assert {"PW": NEW_PASSWORD, "ROLE": "app_admin", "DB": "postgres"} in azure.driver.envs[before:]
    assert not any(NEW_PASSWORD in word for argv in azure.driver.execs for word in argv)


async def test_a_weak_new_admin_password_is_refused_before_any_command(azure: Setup) -> None:
    await create_server(azure)
    before = len(azure.driver.execs)
    refused = await azure.http.patch(
        f"{PG}/app-db?{PG_VERSION}",
        json={"properties": {"administratorLoginPassword": "weak"}},
        headers=auth_header(azure),
    )
    assert refused.status_code == 400
    assert refused.json()["error"]["code"] == "PasswordNotComplex"
    assert len(azure.driver.execs) == before


async def test_a_server_whose_container_does_not_start_is_failed_and_keeps_its_volume(
    azure: Setup,
) -> None:
    await create_server(azure)
    volumes = set(azure.driver.volumes)

    async def refuse(spec: object) -> NoReturn:
        raise Refused("NotSupported", "The memory would pass the total limit.", 400)

    azure.driver.run = refuse  # the box would raise this refusal itself
    changed = await azure.http.put(
        f"{PG}/app-db/configurations/max_connections?{PG_VERSION}",
        json={"properties": {"value": "200"}},
        headers=auth_header(azure),
    )
    assert changed.status_code == 200, changed.text
    shown = await azure.http.get(f"{PG}/app-db?{PG_VERSION}", headers=auth_header(azure))
    assert shown.json()["properties"]["state"] == "Failed"
    assert volumes <= azure.driver.volumes
