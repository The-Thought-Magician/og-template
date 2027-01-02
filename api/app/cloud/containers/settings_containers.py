"""Settings of the shared container driver, see docs/cloud/containers.md.

Every value is off or safe by default. Containers stay off until CLOUD_RUN_CONTAINERS is true.
"""

from typing import Self

from pydantic import Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class ContainerSettings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore", env_ignore_empty=True)

    # Off until true: every call that needs containers is refused, and the socket is not touched.
    cloud_run_containers: bool = False
    # The Docker socket on this machine. Only this one is ever spoken to.
    container_socket: str = "/var/run/docker.sock"
    # Every name we make starts with this, so the owner can see ours in Docker's own lists.
    container_name_prefix: str = Field(default="ourcloud-", pattern=r"^[a-z0-9][a-z0-9-]{0,15}$")
    # The lowest host port on 127.0.0.1 given to containers.
    container_port_min: int = Field(default=20000, ge=1024, le=65535)
    # The highest host port on 127.0.0.1 given to containers.
    container_port_max: int = Field(default=29999, ge=1024, le=65535)
    # The most memory one container may ask for, in MB.
    container_max_memory_mb: int = Field(default=2048, ge=16)
    # The most CPUs one container may ask for, a count that may be a fraction.
    container_max_cpus: float = Field(default=2.0, gt=0, le=64)
    # The most processes one container may ask for, a count.
    container_max_pids: int = Field(default=512, ge=8)
    # The most disk one container may ask for, in MB.
    container_max_disk_mb: int = Field(default=10240, ge=64)
    # The most memory all our running containers may use together, in MB.
    container_total_memory_mb: int = Field(default=4096, ge=16)
    # The most CPUs all our running containers may use together, a count.
    container_total_cpus: float = Field(default=4.0, gt=0)
    # The most disk all our containers and volumes may use together, in MB.
    container_total_disk_mb: int = Field(default=20480, ge=64)
    # The most containers of ours, running or stopped, a count.
    container_total_containers: int = Field(default=16, ge=1)
    # Build folders and image archives are read only from this folder. Empty is off.
    container_files_dir: str = ""
    # An image archive is streamed, so this only caps its size.
    container_max_upload_mb: int = Field(default=1024, ge=1)
    # A build context is kept in memory while it is sent, so its cap is small.
    container_max_build_mb: int = Field(default=64, ge=1)
    # The memory limit of an image build, in MB.
    container_build_memory_mb: int = Field(default=1024, ge=64)
    # A copy into or out of a container or volume is kept in memory, so this caps its size in both
    # directions.
    container_max_copy_mb: int = Field(default=64, ge=1)
    # An image already on this machine, used as the helper that writes a file into a volume. Empty
    # is off.
    container_helper_image: str = ""

    @field_validator("container_socket", "container_files_dir")
    @classmethod
    def _absolute_or_empty(cls, value: str) -> str:
        """A path is absolute, or empty for off. A relative path would depend on where the app
        starts."""
        if value and not value.startswith("/"):
            raise ValueError("The container paths must be absolute, starting with a slash.")
        return value

    @model_validator(mode="after")
    def _ranges_fit(self) -> Self:
        """A port range must run from low to high, and one container must fit inside the totals."""
        if self.container_port_min > self.container_port_max:
            raise ValueError("CONTAINER_PORT_MIN must not be above CONTAINER_PORT_MAX.")
        if self.container_max_memory_mb > self.container_total_memory_mb:
            raise ValueError("CONTAINER_MAX_MEMORY_MB must not be above CONTAINER_TOTAL_MEMORY_MB.")
        if self.container_max_cpus > self.container_total_cpus:
            raise ValueError("CONTAINER_MAX_CPUS must not be above CONTAINER_TOTAL_CPUS.")
        if self.container_max_disk_mb > self.container_total_disk_mb:
            raise ValueError("CONTAINER_MAX_DISK_MB must not be above CONTAINER_TOTAL_DISK_MB.")
        return self
