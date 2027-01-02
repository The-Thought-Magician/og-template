"""Settings of Compute Engine virtual machines, see docs/cloud/compute-google-vms.md.

Every value is off or safe by default. The calls are refused until GOOGLE_VMS_ENABLED is true, and
the calls
that start a machine also need CLOUD_RUN_CONTAINERS, the container driver's switch.
"""

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class GoogleVmsSettings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore", env_ignore_empty=True)

    # Off until true: every call of the service is refused with a plain sentence.
    google_vms_enabled: bool = False
    # Machines kept at once, deleted ones not counted.
    google_vms_max: int = Field(default=8, ge=1, le=64)
    # The zones this machine answers for, comma separated. A zone not listed is not found.
    google_vms_zones: str = "us-central1-a"
    # JSON object: an image name or "family/<name>" -> a local Docker image. Empty means no image is
    # built in.
    google_vms_images: str = ""
    # Disk of a machine when its boot disk gives no size, in MB. A size above this is capped at it.
    google_vms_disk_mb: int = Field(default=2048, ge=64, le=10240)
    # The stop wait before the kill, in seconds.
    google_vms_grace_s: int = Field(default=30, ge=0, le=120)
