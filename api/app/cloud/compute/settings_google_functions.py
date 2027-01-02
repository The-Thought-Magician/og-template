"""Settings of the Google Cloud Functions and Cloud Build calls, see docs/cloud/compute-google.md.

Every value is off or safe by default. With functions off, a call that would deploy or build is
refused with a plain sentence, and reads of what exists still answer.
"""

import re

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

RUNTIME = re.compile(r"[a-z][a-z0-9]{1,30}")
IMAGE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/@-]{0,254}")


class GoogleFunctionsSettings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore", env_ignore_empty=True)

    # Off until true: deploys and builds are refused. The driver must be on as well, see containers.
    google_functions_enabled: bool = False
    # Runtime name (such as python312) -> base image. Only these runtimes can be deployed.
    google_functions_runtimes: dict[str, str] = Field(default_factory=dict)
    # Functions one project may keep in a location.
    google_functions_max_functions: int = Field(default=32, ge=1, le=1024)
    # A source archive is sent as one request body, and the cloud calls take 8 MB at most.
    google_functions_max_source_mb: int = Field(default=8, ge=1, le=8)
    # How long an upload URL works, in minutes. After that the upload is gone.
    google_functions_upload_minutes: int = Field(default=60, ge=1, le=1440)
    # Builds that are still waiting or running, across all projects.
    google_functions_max_running_builds: int = Field(default=4, ge=1, le=64)
    # Longest time one build may run, in minutes.
    google_functions_build_minutes: int = Field(default=10, ge=1, le=120)
    # Memory of each build step's container, in MB. Its CPU share and disk are fixed in the runner.
    google_functions_build_memory_mb: int = Field(default=1024, ge=64, le=8192)
    # The log of a build is kept in its row, and cut to this size from its start.
    google_functions_max_log_kb: int = Field(default=256, ge=1, le=4096)
    # How long a 1st gen call or webhook waits for its box, in seconds. The cloud's own limit is
    # 540.
    google_functions_call_seconds: int = Field(default=60, ge=1, le=540)

    @field_validator("google_functions_runtimes")
    @classmethod
    def _runtimes_valid(cls, value: dict[str, str]) -> dict[str, str]:
        """A runtime name and its image are checked here, so a bad setting stops the start."""
        for name, image in value.items():
            if not RUNTIME.fullmatch(name):
                raise ValueError(
                    "A runtime name is lower-case letters and digits, such as python312."
                )
            if not IMAGE.fullmatch(image):
                raise ValueError("A runtime image is an image reference, such as python:3.12-slim.")
        return value
