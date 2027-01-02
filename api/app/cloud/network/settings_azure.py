"""Settings of the network part for Azure: the one location this server answers for, and the
limits of each kind of resource. The switches for gateways, load balancers, DNS and certificates
are shared by all clouds and are read from settings_amazon.py (`network_settings()`). Read these
with `azure_network_settings()`, which is cached; tests replace it."""

from functools import lru_cache

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class AzureNetworkSettings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore", env_ignore_empty=True)

    # The one location name this server answers for. A resource in another location is refused.
    network_azure_location: str = Field(default="local", pattern=r"^[a-z0-9]{1,40}$")
    # Zones on this server, in all subscriptions.
    network_azure_zone_limit: int = Field(default=50, ge=1, le=10000)
    # Record sets in one zone. Azure's own limit is set per zone and is not in the spec.
    network_azure_record_set_limit: int = Field(default=10000, ge=1, le=100000)
    # Values in one record set, such as the A addresses of one name.
    network_azure_record_value_limit: int = Field(default=100, ge=1, le=1000)
    # API Management services on this server.
    network_azure_service_limit: int = Field(default=5, ge=1, le=100)
    # APIs and operations in one API Management service.
    network_azure_api_limit: int = Field(default=200, ge=1, le=10000)
    # Application gateways on this server.
    network_azure_gateway_limit: int = Field(default=10, ge=1, le=100)
    # Certificate orders on this server.
    network_azure_order_limit: int = Field(default=100, ge=1, le=10000)


@lru_cache(maxsize=1)
def azure_network_settings() -> AzureNetworkSettings:
    return AzureNetworkSettings()
