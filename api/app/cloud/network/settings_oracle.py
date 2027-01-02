"""Settings of the network part for Oracle Cloud: API Gateway, Load Balancing, DNS and
Certificates Management. Each service is off until the owner turns it on, and a call to a service
that is off is refused with a plain sentence. The proxy and the DNS server listen on 127.0.0.1 only
(their port is in settings_amazon). Read them with `oracle_network_settings()`, which is cached;
tests replace it."""

from functools import lru_cache

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class OracleNetworkSettings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore", env_ignore_empty=True)

    # API Gateway gateways, deployments and work requests. Off: every call is refused.
    oracle_network_gateways_enabled: bool = False
    # Load Balancing load balancers, backend sets, backends, listeners and hostnames.
    oracle_network_balancers_enabled: bool = False
    # DNS zones and records, answered by our own DNS server.
    oracle_network_dns_enabled: bool = False
    # Certificates Management certificates, issued by our authority or imported.
    oracle_network_certificates_enabled: bool = False
    # Whether a backend or a gateway route may point at a loopback or private address. Off means
    # public addresses only, as for pushes; on is for a machine whose services listen locally.
    oracle_network_local_targets: bool = False
    # The end of the names our gateways and load balancers get: `<name>.<suffix>`.
    oracle_network_host_suffix: str = Field(default="local", pattern=r"^[a-z0-9][a-z0-9.-]{0,60}$")
    # How many days a certificate of our authority lasts when the call does not say.
    oracle_network_certificate_days: int = Field(default=90, ge=1, le=397)


@lru_cache(maxsize=1)
def oracle_network_settings() -> OracleNetworkSettings:
    return OracleNetworkSettings()
