"""Settings of the SQL calls of RDS and ElastiCache. Each has an off or safe default.

They are read from the environment like app/config.py, and docs/cloud/sql-amazon.md lists them.
"""

from functools import cache

from pydantic import Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class SqlSettings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore", env_ignore_empty=True)

    # Off: every call that needs a container is refused with a plain sentence.
    cloud_sql_enabled: bool = False
    # The most instances (databases and caches together) this server keeps.
    cloud_sql_max_instances: int = Field(default=4, ge=1, le=64)
    # Each snapshot is kept in the database; a larger one is refused before it is stored.
    cloud_sql_snapshot_max_mb: int = Field(default=256, ge=1, le=4096)
    # The first host port on 127.0.0.1 for instances; default range 26000-26099.
    cloud_sql_port_from: int = Field(default=26000, ge=1024, le=65535)
    # The last host port on 127.0.0.1 for instances; default range 26000-26099.
    cloud_sql_port_to: int = Field(default=26099, ge=1024, le=65535)

    @model_validator(mode="after")
    def ports_in_order(self) -> "SqlSettings":
        if self.cloud_sql_port_from > self.cloud_sql_port_to:
            raise ValueError("CLOUD_SQL_PORT_FROM must not be above CLOUD_SQL_PORT_TO.")
        return self


@cache
def sql_settings() -> SqlSettings:
    """The settings, read once per process. A test that changes the environment clears this
    cache."""
    return SqlSettings()
