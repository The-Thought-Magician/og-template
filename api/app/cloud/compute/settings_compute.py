"""Settings of the compute part: functions (Lambda) and build pipelines (CodeBuild), see
docs/cloud/compute-amazon-functions.md.

Every value is off or safe by default. Functions and builds stay off until their switch is true.
Functions and builds also need containers: CLOUD_RUN_CONTAINERS must be true as well.
"""

from typing import Self

from pydantic import Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

# Runtime name -> the base image it is built on. Each image is an open image of the cloud's own
# runtime family. Another runtime is refused until the owner adds it here.
DEFAULT_BASE_IMAGES: dict[str, str] = {
    "python3.12": "public.ecr.aws/lambda/python:3.12",
    "python3.13": "public.ecr.aws/lambda/python:3.13",
    "nodejs22.x": "public.ecr.aws/lambda/nodejs:22",
    "nodejs24.x": "public.ecr.aws/lambda/nodejs:24",
}


class ComputeSettings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore", env_ignore_empty=True)

    # Functions are off until true: every function call is refused with a plain sentence.
    functions_enabled: bool = False
    # Build projects are off until true: every build call is refused with a plain sentence.
    builds_enabled: bool = False
    # The account number the function ARNs carry. A fixed fake number, as local clouds use.
    functions_account_id: str = Field(default="000000000000", pattern=r"^\d{12}$")
    # The most memory one function may ask for, in MB (Lambda allows up to 10240).
    functions_max_memory_mb: int = Field(default=2048, ge=128, le=10240)
    # The longest timeout one function may ask for, in seconds.
    functions_max_timeout_s: int = Field(default=300, ge=1, le=900)
    # The largest code zip of a function, in MB.
    functions_max_code_mb: int = Field(default=50, ge=1, le=50)
    # The largest unpacked size of a function's code or a layer, in MB.
    functions_max_unzipped_mb: int = Field(default=100, ge=1, le=250)
    # The most function invocations running at once on this machine, a count.
    functions_max_concurrent: int = Field(default=4, ge=1, le=100)
    # Seconds an idle warm function container is kept before it is removed.
    functions_idle_seconds: int = Field(default=300, ge=10, le=3600)
    # How long a new box may take to answer its first call.
    functions_init_seconds: int = Field(default=20, ge=1, le=120)
    # Pull the base image when a function needs it and it is not here. Off: pull it by hand first.
    functions_pull_images: bool = False
    # A JSON object from runtime name to base image; a runtime not in it is refused.
    functions_base_images: dict[str, str] = Field(default_factory=lambda: dict(DEFAULT_BASE_IMAGES))
    # The most builds running at once on this machine, a count.
    builds_max_running: int = Field(default=2, ge=1, le=20)
    # The most build projects on this machine, a count.
    builds_max_projects: int = Field(default=50, ge=1, le=1000)
    # The longest timeout a build or project may ask for, in minutes.
    builds_max_minutes: int = Field(default=120, ge=5, le=480)
    # Memory of a small build, in MB.
    builds_small_mb: int = Field(default=1024, ge=64)
    # Memory of a medium build, in MB.
    builds_medium_mb: int = Field(default=2048, ge=64)
    # Memory of a large build, in MB.
    builds_large_mb: int = Field(default=4096, ge=64)
    # The log of a build is kept in the database, and cut to this size from its start.
    builds_max_log_kb: int = Field(default=256, ge=1, le=4096)
    # True pulls a build's image before it starts; false means it must be here already.
    builds_pull_images: bool = False
    # Event source mappings read their queues in the background only when this is true, with
    # functions on.
    functions_event_sources_enabled: bool = False
    # Seconds between two passes over the mappings. Each pass takes one batch from each enabled
    # mapping.
    functions_event_poll_seconds: float = Field(default=1.0, ge=0.1, le=60.0)

    @field_validator("functions_account_id")
    @classmethod
    def _twelve_digits(cls, value: str) -> str:
        """An account number is 12 digits, as Amazon's ARNs carry it."""
        if len(value) != 12 or not (value.isascii() and value.isdigit()):
            raise ValueError("FUNCTIONS_ACCOUNT_ID must be 12 digits.")
        return value

    @field_validator("functions_base_images")
    @classmethod
    def _images_named(cls, value: dict[str, str]) -> dict[str, str]:
        """A runtime name and an image reference, both non-empty, and no dash at the start of an
        image."""
        for runtime, image in value.items():
            if not runtime or not image or image.startswith("-") or len(image) > 255:
                raise ValueError("FUNCTIONS_BASE_IMAGES maps a runtime name to an image reference.")
        return value

    @model_validator(mode="after")
    def _ranges_fit(self) -> Self:
        """The three build sizes keep their order, so a small build never gets more memory than a
        large one."""
        if (
            self.builds_small_mb > self.builds_medium_mb
            or self.builds_medium_mb > self.builds_large_mb
        ):
            raise ValueError(
                "BUILDS_SMALL_MB must not be above BUILDS_MEDIUM_MB, "
                "nor that above BUILDS_LARGE_MB."
            )
        return self
