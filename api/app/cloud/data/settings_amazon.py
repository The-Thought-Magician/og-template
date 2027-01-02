"""Settings of the DynamoDB server, read from the environment with the DYNAMO_ prefix.

Each value has a safe default, and each is named in docs/cloud/data-amazon.md. The defaults are
the limits DynamoDB's own documents give for a Region, except where the docs say so.
"""

from functools import lru_cache

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class DynamoSettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="DYNAMO_", env_file=".env", extra="ignore", env_ignore_empty=True
    )

    # DynamoDB calls are off until this is true: each is refused with a plain sentence.
    enabled: bool = False
    # Tables a server may hold. DynamoDB's default is 2,500 tables per account and Region.
    max_tables: int = Field(default=2500, ge=1, le=100_000)
    # Hours a stream keeps its records. The AWS docs say 24; the docs fetched did not confirm it.
    stream_hours: int = Field(default=24, ge=1, le=168)
    # Days of point-in-time history kept, and the most a table may ask for.
    history_days: int = Field(default=35, ge=1, le=35)
    # Items a TTL sweep removes in one round, so a round holds its locks briefly.
    ttl_batch: int = Field(default=500, ge=1, le=10_000)
    # Minutes an idempotency token is kept after its call completes.
    token_minutes: int = Field(default=10, ge=1, le=60)
    # Folder this server keeps exported and imported files in, with one folder per bucket name.
    # Empty, the default, means there is no folder: exports and imports are then refused.
    export_dir: str = Field(default="")
    # Items one export or one import may hold, so that a call stays inside one transaction.
    file_max_items: int = Field(default=100_000, ge=1, le=1_000_000)
    # Bytes of one file, as it is read or written uncompressed.
    file_max_bytes: int = Field(default=64 * 1024 * 1024, ge=1024, le=1024 * 1024 * 1024)


@lru_cache(maxsize=1)
def dynamo_settings() -> DynamoSettings:
    return DynamoSettings()
