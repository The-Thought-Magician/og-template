"""Cloud SQL settings as the handlers check and store them: the database flags, the user labels,
the backup and IP settings that are off, and the checks that refuse the rest.
"""

from typing import Any

import pytest

from app.cloud.call import Refused
from app.cloud.sql import google_sql as sql

from .test_sql_google_handlers import (  # noqa: F401  (the fixtures and the helpers of the handler tests)
    FakeDriver,
    Site,
    act,
    driver,
    make_running,
    site,
)


async def patch_settings(site: Site, settings: dict[str, Any]) -> dict[str, Any]:
    """Patches the settings of the instance `db-1` and returns its state after the change."""
    await act(site, sql.patch_instance, ("p", "db-1"), method="PATCH", body={"settings": settings})
    return await act(site, sql.get_instance, ("p", "db-1"), method="GET")


async def test_backup_and_ip_settings_that_are_off_are_accepted(
    site: Site, driver: FakeDriver
) -> None:
    await make_running(site)
    got = await patch_settings(
        site,
        {"backupConfiguration": {"enabled": False}, "ipConfiguration": {"ipv4Enabled": False}},
    )
    assert got["settings"]["backupConfiguration"]["enabled"] is False
    assert got["settings"]["ipConfiguration"]["ipv4Enabled"] is False


async def test_a_database_flag_must_be_a_name_and_a_value_in_a_list(
    site: Site, driver: FakeDriver
) -> None:
    await make_running(site)
    for flags in ("work_mem", [5], [{"name": "work_mem", "value": "64", "extra": 1}]):
        with pytest.raises(Refused) as caught:
            await patch_settings(site, {"databaseFlags": flags})
        assert caught.value.code == "INVALID_ARGUMENT"


async def test_a_text_flag_takes_one_of_its_choices_and_is_shown_back(
    site: Site, driver: FakeDriver
) -> None:
    await make_running(site)
    got = await patch_settings(site, {"databaseFlags": [{"name": "log_statement", "value": "ddl"}]})
    assert got["settings"]["databaseFlags"] == [{"name": "log_statement", "value": "ddl"}]
    with pytest.raises(Refused) as caught:
        await patch_settings(site, {"databaseFlags": [{"name": "log_statement", "value": "all!"}]})
    assert caught.value.code == "INVALID_ARGUMENT"


async def test_user_labels_are_a_map_of_labels_and_nothing_else(
    site: Site, driver: FakeDriver
) -> None:
    await make_running(site)
    with pytest.raises(Refused) as caught:
        await patch_settings(site, {"userLabels": ["team"]})
    assert caught.value.code == "INVALID_ARGUMENT"
    got = await patch_settings(site, {"userLabels": {"team": "data"}})
    assert got["settings"]["userLabels"] == {"team": "data"}
