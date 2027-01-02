"""Settings of Oracle's container instances, see docs/cloud/compute-oracle-containers.md.

Every value is off or safe by default. The calls are refused until ORACLE_CONTAINERS_ENABLED is
true,
and the calls that start a container also need CLOUD_RUN_CONTAINERS, the container driver's switch.
"""

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class OracleContainersSettings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore", env_ignore_empty=True)

    # Off until true: every call of the service is refused with a plain sentence.
    oracle_containers_enabled: bool = False
    # Container instances kept at once, deleted ones not counted.
    oracle_containers_max_instances: int = Field(default=8, ge=1, le=64)
    # Size of each empty folder volume an instance asks for, in MB.
    oracle_containers_volume_mb: int = Field(default=512, ge=64, le=10240)
    # Disk of the one container of an instance, in MB. It must not be above the driver's limit.
    oracle_containers_disk_mb: int = Field(default=2048, ge=64, le=10240)
    # The stop wait when a stop or restart has no graceful timeout of its own, in seconds.
    oracle_containers_grace_s: int = Field(default=30, ge=0, le=120)
