"""Settings of Oracle's SQL part: Autonomous Database and OCI Cache. Each one has a safe default.

The part is off until `ORACLE_SQL_ENABLED` is true, and then every call is answered. Its containers
also need `CLOUD_RUN_CONTAINERS=true` (app/cloud/containers), so with that off a create is refused.
"""

from functools import cache

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

IMAGE = r"^[a-z0-9][a-z0-9._/:-]{0,120}$"


class OracleSqlSettings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore", env_ignore_empty=True)

    # Off until true: every call of this part is refused with a plain sentence.
    oracle_sql_enabled: bool = False
    # The PostgreSQL image an Autonomous Database runs as. It stands in for Oracle's engine.
    oracle_sql_postgres_image: str = Field(default="postgres:16-alpine", pattern=IMAGE)
    # The container image for OCI Cache engine VALKEY_7_2.
    oracle_sql_valkey_7_2_image: str = Field(default="valkey/valkey:7.2-alpine", pattern=IMAGE)
    # The container image for OCI Cache engine VALKEY_8_1.
    oracle_sql_valkey_8_1_image: str = Field(default="valkey/valkey:8.1-alpine", pattern=IMAGE)
    # The container image for OCI Cache engine VALKEY_9_2.
    oracle_sql_valkey_9_2_image: str = Field(default="valkey/valkey:9.2-alpine", pattern=IMAGE)
    # How many instances (databases and cache clusters, not deleted) this part may keep at once.
    oracle_sql_max_instances: int = Field(default=8, ge=1, le=64)
    # The first host port for instances, inside the driver's range, apart from other parts.
    oracle_sql_port_from: int = Field(default=26300, ge=1024, le=65535)
    # The last host port for instances, inside the driver's range, apart from other parts.
    oracle_sql_port_to: int = Field(default=26399, ge=1024, le=65535)
    # Memory given to one CPU of an instance, in MB. The container limits still apply on top.
    oracle_sql_memory_per_cpu_mb: int = Field(default=2048, ge=256, le=8192)
    # Disk of one database's backup volume, in MB. Backups of one database together must fit in it.
    oracle_sql_backup_max_mb: int = Field(default=2048, ge=64, le=102400)


@cache
def sql_settings() -> OracleSqlSettings:
    """Read once per process. A test that changes the settings clears this cache first."""
    return OracleSqlSettings()
