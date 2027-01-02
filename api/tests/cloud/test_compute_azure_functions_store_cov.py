"""Azure Functions store helpers that need no database: the settings of an app are sealed with
CLOUD_SECRET and open to the same pairs; with no sealed text they open to none; and with no
CLOUD_SECRET the store refuses to seal at all."""

import pytest

from app.cloud.call import Refused
from app.cloud.compute import azure_functions_store as store
from app.config import Settings


def test_settings_sealed_with_the_server_secret_open_to_the_same_pairs(
    cloud_settings: Settings,
) -> None:
    sealed = store.seal_settings(cloud_settings, {"B": "2", "A": "1"})
    assert store.open_settings(cloud_settings, sealed) == {"A": "1", "B": "2"}


def test_no_sealed_settings_open_to_no_pairs(cloud_settings: Settings) -> None:
    assert store.open_settings(cloud_settings, "") == {}


def test_a_store_without_cloud_secret_refuses_to_seal(cloud_settings: Settings) -> None:
    without = cloud_settings.model_copy(update={"cloud_secret": None})
    with pytest.raises(Refused) as error:
        store.seal(without, "value")
    assert (error.value.status, error.value.code) == (503, "ServiceUnavailable")
    assert error.value.message == "Set CLOUD_SECRET on this machine, then try again."
