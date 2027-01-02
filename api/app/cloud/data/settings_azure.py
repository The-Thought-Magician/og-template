"""Settings of the Azure data services: Table Storage and Cosmos DB for NoSQL. Off by default."""

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class AzureDataSettings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore", env_ignore_empty=True)

    # Turns Azure Table Storage calls on; false refuses them.
    azure_tables_enabled: bool = False
    # Turns Cosmos DB calls on; false refuses them.
    azure_cosmos_enabled: bool = False
    # Rows one query or filter may look at in one call. Past it, the answer carries a
    # continuation, so no call can read a whole large table in one go.
    azure_data_scan_rows: int = Field(default=10_000, ge=100, le=1_000_000)
    # Seconds one query may run before it is stopped with a refusal.
    azure_data_query_seconds: float = Field(default=10.0, gt=0, le=120)
    # The largest Cosmos document. 2 MB is the limit the SDK source shows; the docs are not read.
    azure_cosmos_item_bytes: int = Field(default=2 * 1024 * 1024, ge=1024, le=16 * 1024 * 1024)
    # The longest SQL text of a Cosmos query or a filter condition.
    azure_cosmos_sql_bytes: int = Field(default=256 * 1024, ge=1024, le=1024 * 1024)


def load() -> AzureDataSettings:
    """The settings from the environment and .env. Each call reads them again."""
    return AzureDataSettings()
