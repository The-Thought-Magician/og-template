"""Settings of the Google Cloud SQL and Memorystore calls.

Off by default in effect: both need containers, and the shared driver's `CLOUD_RUN_CONTAINERS`
is false, so every call that needs one is refused with a plain sentence. The names start with
GOOGLE_SQL_ so they never share a variable with the RDS part (CLOUD_SQL_*).
The host ports are in the shared driver's range and do not overlap the other SQL parts.
"""

from functools import cache

from pydantic import Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class GoogleSqlSettings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore", env_ignore_empty=True)

    # The first host port on 127.0.0.1 for instances, inside the container driver's range.
    google_sql_ports_from: int = Field(default=26100, ge=1024, le=65535)
    # The last host port on 127.0.0.1 for instances, inside the container driver's range.
    google_sql_ports_to: int = Field(default=26199, ge=1024, le=65535)
    # The biggest data disk an instance may ask for, in GB. Our own cap, not Google's.
    google_sql_max_disk_gb: int = Field(default=1024, ge=10, le=65536)
    # How many instances this server may hold, in all projects. Our own cap.
    google_sql_max_instances: int = Field(default=5, ge=0, le=100)
    # The regions this server answers for, as a comma list. Memorystore's locations calls list
    # these,
    # and a create in any other region is refused as not found. Our own list, not Google's.
    google_sql_locations: str = Field(default="us-central1", max_length=400)

    @model_validator(mode="after")
    def ports_in_order(self) -> "GoogleSqlSettings":
        if self.google_sql_ports_to < self.google_sql_ports_from:
            raise ValueError("GOOGLE_SQL_PORTS_TO must not be below GOOGLE_SQL_PORTS_FROM.")
        return self

    @property
    def locations(self) -> tuple[str, ...]:
        """The regions named in GOOGLE_SQL_LOCATIONS, in order, without repeats."""
        seen: dict[str, None] = {}
        for piece in self.google_sql_locations.split(","):
            if piece.strip():
                seen[piece.strip()] = None
        return tuple(seen)


@cache
def load() -> GoogleSqlSettings:
    """The settings, read once. Tests that change the environment call `load.cache_clear()`."""
    return GoogleSqlSettings()
