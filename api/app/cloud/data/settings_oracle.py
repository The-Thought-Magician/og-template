"""Settings of Oracle NoSQL: the tables and the limits on one machine. Everything is off or small by
default. Each name is read from the environment as its upper-case form, such as
ORACLE_NOSQL_ENABLED=true."""

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class NosqlSettings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore", env_ignore_empty=True)

    # Off: every table call is refused with a plain sentence until the owner turns it on.
    oracle_nosql_enabled: bool = False
    # Most tables one machine keeps, across all keys.
    oracle_nosql_max_tables: int = Field(default=100, ge=1, le=10_000)
    # The most rows one query may read before it stops, a count.
    oracle_nosql_query_rows: int = Field(default=10_000, ge=1, le=1_000_000)
    # The default and longest time one query may run, in seconds.
    oracle_nosql_query_seconds: float = Field(default=5.0, gt=0, le=60)
    # The default and largest number of bytes one query may read.
    oracle_nosql_query_bytes: int = Field(default=16 * 1024 * 1024, ge=1024)
    # Most rows of one write_multiple or one page of a list.
    oracle_nosql_page_limit: int = Field(default=1000, ge=1, le=10_000)
