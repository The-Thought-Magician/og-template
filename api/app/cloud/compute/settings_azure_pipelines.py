"""Settings of Azure Pipelines (builds), see docs/cloud/compute-azure-pipelines.md.

Every value is off or safe by default. Builds stay off until AZURE_PIPELINES_ENABLED is true, and
they
also need the container driver, CLOUD_RUN_CONTAINERS=true, because each build runs in a container.
"""

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class AzurePipelinesSettings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore", env_ignore_empty=True)

    # Off until true: every definition and build call is refused with a plain sentence.
    azure_pipelines_enabled: bool = False
    # The one image every build runs in. An Azure pool name is not a machine here, so the image must
    # be on this machine already.
    azure_pipelines_image: str = Field(
        default="alpine:3.20", pattern=r"^[A-Za-z0-9][A-Za-z0-9._:/@-]{0,254}$"
    )
    # Memory of the build's container, in MB.
    azure_pipelines_memory_mb: int = Field(default=1024, ge=64, le=8192)
    # Builds running at once on this machine.
    azure_pipelines_max_running: int = Field(default=2, ge=1, le=20)
    # Definitions one organization and project may keep.
    azure_pipelines_max_definitions: int = Field(default=200, ge=1, le=10000)
    # The longest a build may run, in minutes, whatever its definition asks for.
    azure_pipelines_max_minutes: int = Field(default=60, ge=1, le=480)
    # The steps of a definition, at most.
    azure_pipelines_max_steps: int = Field(default=50, ge=1, le=200)
    # The logs of one build are kept in the database, and cut to this size from its start.
    azure_pipelines_max_log_kb: int = Field(default=256, ge=1, le=4096)
