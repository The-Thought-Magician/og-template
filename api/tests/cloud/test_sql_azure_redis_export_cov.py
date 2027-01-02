"""Exports and imports of an Azure cache's RDB file over HTTP: the checks on the body, a cache that
is not running, the newest export that an import names by its prefix, and the limit of ten
exports, whose oldest file is removed when an eleventh is kept. The fake driver of the server tests
records the copies and removals.
"""

import httpx
import pytest

from .test_sql_azure_engine_cov import fail_every_command
from .test_sql_azure_servers import (  # noqa: F401  (the fixtures and helpers of the server tests)
    CACHE_VERSION,
    REDIS,
    Setup,
    auth_header,
    azure,
    driver,
)

EXPORT_BODY = {"format": "RDB", "prefix": "nightly", "container": "backups"}
SKU = {"name": "Standard", "family": "C", "capacity": 1}


async def make_cache(azure: Setup) -> None:
    made = await azure.http.put(
        f"{REDIS}/c1?{CACHE_VERSION}",
        json={"location": "westus", "properties": {"sku": SKU, "enableNonSslPort": True}},
        headers=auth_header(azure),
    )
    assert made.status_code == 201


async def post(azure: Setup, action: str, body: object) -> httpx.Response:
    return await azure.http.post(
        f"{REDIS}/c1/{action}?{CACHE_VERSION}", json=body, headers=auth_header(azure)
    )


async def test_an_export_needs_a_container_and_a_prefix_of_letters_digits_and_dashes(
    azure: Setup,
) -> None:
    await make_cache(azure)
    no_container = await post(azure, "export", {"format": "RDB", "prefix": "nightly"})
    assert no_container.status_code == 400
    assert no_container.json()["error"]["code"] == "InvalidParameter"
    for prefix in ("Nightly_1", "-lead", "x" * 41):
        response = await post(azure, "export", {**EXPORT_BODY, "prefix": prefix})
        assert response.status_code == 400, prefix
        assert response.json()["error"]["code"] == "InvalidParameter"
    assert not any(job[0] == "cp" for job in azure.driver.jobs), "nothing is copied when refused"


async def test_an_export_of_a_cache_that_is_not_running_is_refused(
    azure: Setup, monkeypatch: pytest.MonkeyPatch
) -> None:
    await make_cache(azure)
    fail_every_command(monkeypatch, azure.driver)
    changed = await azure.http.patch(
        f"{REDIS}/c1?{CACHE_VERSION}",
        json={"properties": {"redisConfiguration": {"maxmemory-policy": "allkeys-lru"}}},
        headers=auth_header(azure),
    )
    assert changed.json()["properties"]["provisioningState"] == "Failed"
    response = await post(azure, "export", EXPORT_BODY)
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "NotSupported"


async def test_the_newest_export_is_imported_and_the_eleventh_export_removes_the_oldest(
    azure: Setup,
) -> None:
    await make_cache(azure)
    for _ in range(11):
        assert (await post(azure, "export", EXPORT_BODY)).status_code == 202
    removals = [job[-1] for job in azure.driver.jobs if job[0] == "rm"]
    assert len(removals) == 1
    assert removals[0].endswith("/export-1.rdb"), "the oldest of the eleven is removed"
    imported = await post(azure, "import", {"format": "RDB", "files": ["nightly"]})
    assert imported.status_code == 202
    copied_in = [job for job in azure.driver.jobs if job[0] == "cp" and job[-1] == "/data/dump.rdb"]
    assert copied_in[-1][-2].endswith("/export-11.rdb"), "the newest export with that prefix"


async def test_an_import_of_a_prefix_no_export_of_this_cache_has_is_refused(azure: Setup) -> None:
    await make_cache(azure)
    await post(azure, "export", EXPORT_BODY)
    response = await post(azure, "import", {"format": "RDB", "files": ["weekly"]})
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "InvalidParameter"
    assert not any(job[0] == "cp" and job[-1] == "/data/dump.rdb" for job in azure.driver.jobs)


@pytest.mark.parametrize("files", ["nightly", ["nightly", "weekly"], [1], []])
async def test_an_import_names_exactly_one_export_prefix_in_a_list(
    azure: Setup, files: object
) -> None:
    await make_cache(azure)
    response = await post(azure, "import", {"format": "RDB", "files": files})
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "InvalidParameter"
    assert not any(job[0] == "cp" for job in azure.driver.jobs)
