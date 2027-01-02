"""Settings of Google's Firestore and Bigtable calls. Off by default.

Read it with load(); the main Settings does not hold these fields.
"""

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class GoogleDataSettings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore", env_ignore_empty=True)

    # Off: every Firestore and Bigtable call is refused until the owner turns it on.
    google_data_enabled: bool = False
    # The most documents or rows one call may read before it is refused, so that one call
    # cannot read a whole table.
    google_data_scan_limit: int = Field(default=100_000, ge=1_000, le=5_000_000)
    # The most seconds one call may spend reading.
    google_data_time_limit: float = Field(default=10.0, gt=0, le=60)
    # The most rows one SQL query may return before it is refused. A query that would return more
    # is refused, never cut short; add a LIMIT or a narrower WHERE.
    google_sql_row_limit: int = Field(default=10_000, ge=1, le=1_000_000)


def load() -> GoogleDataSettings:
    """The settings from the environment and .env. Each call reads them again."""
    return GoogleDataSettings()
