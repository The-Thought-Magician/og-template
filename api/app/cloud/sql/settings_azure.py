"""Settings of the Azure part of the SQL service: Azure Database for PostgreSQL and Azure Cache for
Redis (Valkey under the hood), and Azure Managed Redis.

Everything is off or safe by default. The instances are containers on this machine, so the
server needs the container driver (CLOUD_RUN_CONTAINERS=true) before any of these calls work.
"""

from pydantic import PositiveInt
from pydantic_settings import BaseSettings, SettingsConfigDict


class AzureSqlSettings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore", env_ignore_empty=True)

    # Off: every call of this part is refused with a plain sentence.
    sql_azure_enabled: bool = False
    # Where the containers' ports are bound. Always a loopback address.
    sql_azure_host: str = "127.0.0.1"
    # The first host port for instances; keep it in the driver's range, apart from other parts.
    sql_azure_port_from: PositiveInt = 26200
    # The last host port for instances; keep it in the driver's range, apart from other parts.
    sql_azure_port_to: PositiveInt = 26299
    # The memory all instances of this part may use together, in MB.
    sql_azure_total_memory_mb: PositiveInt = 4096
    # How many instances of this part may exist at once.
    sql_azure_max_instances: PositiveInt = 8
    # The Postgres image; the tag is the version the client asked for, such as postgres:17.
    sql_azure_postgres_image: str = "postgres"
    # The Valkey image, which stands in for Azure Cache for Redis.
    sql_azure_valkey_image: str = "valkey/valkey:8"
    # The most bytes one cache keeps in its exports (its RDB files), across all of them.
    sql_azure_export_max_mb: PositiveInt = 256
