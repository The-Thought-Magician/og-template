"""Settings of the Azure container and virtual machine calls, see
docs/cloud/compute-azure-containers.md
and docs/cloud/compute-azure-vms.md.

Every value is off or safe by default. With the switches false, every call is refused and nothing is
written.
Containers and machines also need CLOUD_RUN_CONTAINERS=true, because they run through the container
driver.
"""

from functools import lru_cache

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class AzureContainersSettings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore", env_ignore_empty=True)

    # Off until true: every Container Apps and Container Instances call is refused with a plain
    # sentence.
    cloud_azure_containers: bool = False
    # Off until true: every virtual machine call is refused with a plain sentence.
    cloud_azure_vms: bool = False
    # The most Container Apps environments in all subscriptions, a count.
    cloud_azure_containers_max_environments: int = Field(default=10, ge=1, le=100)
    # The most container apps in all subscriptions, a count.
    cloud_azure_containers_max_apps: int = Field(default=50, ge=1, le=1000)
    # The most container groups in all subscriptions, a count.
    cloud_azure_containers_max_groups: int = Field(default=50, ge=1, le=1000)
    # The most virtual machines in all subscriptions, a count.
    cloud_azure_vms_max: int = Field(default=10, ge=1, le=200)
    # Most secret values of one app or group.
    cloud_azure_containers_max_secrets: int = Field(default=50, ge=1, le=500)
    # Processes allowed in each container (the driver checks this against its own maximum).
    cloud_azure_containers_pids: int = Field(default=256, ge=8, le=4096)
    # Writable size of a container, and of each empty volume, in MB.
    cloud_azure_containers_disk_mb: int = Field(default=1024, ge=64, le=10240)
    # A JSON object that maps "publisher/offer/sku" of a marketplace image to a local image name
    # that the
    # driver can run. Empty means no marketplace image is known, so every machine create is refused.
    cloud_azure_vms_images: str = ""


@lru_cache(maxsize=1)
def azure_containers_settings() -> AzureContainersSettings:
    return AzureContainersSettings()
