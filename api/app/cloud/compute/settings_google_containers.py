"""Settings of the Google Cloud Run calls (services, worker pools, jobs), see
docs/cloud/compute-google-containers.md.

Every value is off or safe by default. With containers off, a call that would start a container is
refused with a plain sentence, and reads of what exists still answer. The shared driver has its own
switch, CLOUD_RUN_CONTAINERS, which must be on as well.
"""

import re
from typing import Self

from pydantic import Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

# An image prefix such as docker.io/library/nginx: the same characters an image name may have.
IMAGE_PREFIX = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/@-]{0,254}")


class GoogleContainersSettings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore", env_ignore_empty=True)

    # Off until true: creates and updates that start a container are refused.
    google_containers_enabled: bool = False
    # Image prefixes this machine may pull. Empty refuses every pull, so no image is run by default.
    google_containers_images: list[str] = Field(default_factory=list)
    # Services, worker pools and jobs kept, across all projects and locations.
    google_containers_max_resources: int = Field(default=16, ge=1, le=256)
    # Revisions kept for one service or worker pool. Older ones are deleted by the owner, not by us.
    google_containers_max_revisions: int = Field(default=20, ge=1, le=200)
    # Empty folders one revision may mount.
    google_containers_max_volumes: int = Field(default=2, ge=0, le=4)
    # The largest empty folder a revision may ask for, in MB.
    google_containers_max_volume_mb: int = Field(default=512, ge=64, le=10240)
    # The size in MB of an empty folder when the call names none.
    google_containers_volume_mb: int = Field(default=512, ge=64, le=10240)
    # The disk limit of each container, in MB.
    google_containers_disk_mb: int = Field(default=1024, ge=64, le=10240)
    # The most processes in each container, a count.
    google_containers_pids: int = Field(default=256, ge=8, le=512)

    @field_validator("google_containers_images")
    @classmethod
    def _prefixes_valid(cls, value: list[str]) -> list[str]:
        """A bad prefix stops the start, so it never reaches Docker."""
        for prefix in value:
            if not IMAGE_PREFIX.fullmatch(prefix):
                raise ValueError(
                    "An image prefix is an image name such as docker.io/library/nginx."
                )
        return value

    @model_validator(mode="after")
    def _volume_default_fits(self) -> Self:
        """The default folder size must not be above the cap, or a call without a size would be
        refused."""
        if self.google_containers_volume_mb > self.google_containers_max_volume_mb:
            raise ValueError(
                "GOOGLE_CONTAINERS_VOLUME_MB must not be above GOOGLE_CONTAINERS_MAX_VOLUME_MB."
            )
        return self
