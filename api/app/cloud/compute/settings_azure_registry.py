"""Settings of Azure Container Registry management, see docs/cloud/compute-azure-registry.md.

Every value is off or safe by default. Every call is refused until CLOUD_AZURE_REGISTRY is true.
"""

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class AzureRegistrySettings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore", env_ignore_empty=True)

    # Off until true: every call of the registry management is refused with a plain sentence.
    cloud_azure_registry: bool = False
    # Registries kept at once on this machine.
    cloud_azure_registry_max: int = Field(default=8, ge=1, le=64)
    # The address the login server of every registry shows: this machine's own host and port, never
    # a real name.
    cloud_azure_registry_host: str = "127.0.0.1:8443"
    # The repositories one registry may hold, as the usage call shows it as its limit.
    cloud_azure_registry_max_repos: int = Field(default=100, ge=1, le=10000)
    # Tasks and runs are off until true. A run also needs the container service
    # (CLOUD_RUN_CONTAINERS=true).
    cloud_azure_registry_runs: bool = False
    # Tasks kept at once in one registry.
    cloud_azure_registry_tasks_max: int = Field(default=20, ge=1, le=500)
    # Runs queued or running at once on this machine. A new run over this count is refused.
    cloud_azure_registry_runs_max: int = Field(default=2, ge=1, le=16)
    # The box each run's steps run in. Its image is pulled by the container service, never built
    # here.
    cloud_azure_registry_run_image: str = "alpine:3.20"
    # Memory of the container a registry run's steps run in, in MB.
    cloud_azure_registry_run_memory_mb: int = Field(default=512, ge=64, le=4096)
    # The longest a run may take, in minutes. A run's timeout above this is refused.
    cloud_azure_registry_run_minutes: int = Field(default=60, ge=1, le=360)
    # The log of one run is cut at this size, and the cut is written into the log.
    cloud_azure_registry_run_log_kb: int = Field(default=1024, ge=1, le=16384)
