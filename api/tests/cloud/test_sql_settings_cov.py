"""The SQL parts' settings: the regions of Google's locations, and the port ranges that must be in
order."""

import pytest
from pydantic import ValidationError

from app.cloud.sql.settings_google import GoogleSqlSettings
from app.cloud.sql.settings_sql_amazon import SqlSettings


def test_google_locations_are_the_named_regions_in_order_without_blanks_or_repeats() -> None:
    settings = GoogleSqlSettings(google_sql_locations="us-central1, ,europe-west1,us-central1,")
    assert settings.locations == ("us-central1", "europe-west1")


def test_google_ports_must_not_end_below_they_start() -> None:
    with pytest.raises(ValidationError, match="GOOGLE_SQL_PORTS_TO"):
        GoogleSqlSettings(google_sql_ports_from=26200, google_sql_ports_to=26100)


def test_amazon_ports_must_not_start_above_they_end() -> None:
    with pytest.raises(ValidationError, match="CLOUD_SQL_PORT_FROM"):
        SqlSettings(cloud_sql_port_from=26100, cloud_sql_port_to=26000)
