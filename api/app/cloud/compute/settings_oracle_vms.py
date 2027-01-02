"""Settings of OCI Compute instances, see docs/cloud/compute-oracle-vms.md.

Every value is off or safe by default. The calls are refused until ORACLE_VMS_ENABLED is true, and
the calls that
start an instance also need CLOUD_RUN_CONTAINERS, the container driver's switch.
"""

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class OracleVmsSettings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore", env_ignore_empty=True)

    # Off until true: every call of the service is refused with a plain sentence.
    oracle_vms_enabled: bool = False
    # Instances kept at once, terminated ones not counted.
    oracle_vms_max: int = Field(default=8, ge=1, le=64)
    # JSON object: an image OCID -> a local Docker image. Empty means no image is built in.
    oracle_vms_images: str = ""
    # Disk of an instance when the launch gives no boot volume size, in MB. A larger size is capped
    # at it.
    oracle_vms_disk_mb: int = Field(default=2048, ge=64, le=10240)
    # The most OCPUs one flexible instance may ask for; one OCPU is one CPU of the box.
    oracle_vms_max_ocpus: int = Field(default=4, ge=1, le=16)
    # The stop wait before the kill, in seconds.
    oracle_vms_grace_s: int = Field(default=30, ge=0, le=120)
