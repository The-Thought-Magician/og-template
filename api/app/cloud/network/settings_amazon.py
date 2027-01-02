"""Settings of the network part for Amazon: API gateways, load balancers, DNS zones and
certificates. Each service is off until the owner turns it on, and the proxy and the DNS server
listen on 127.0.0.1 only. Read them with `network_settings()`, which is cached; tests replace it."""

from functools import lru_cache

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class NetworkSettings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore", env_ignore_empty=True)

    # API Gateway (REST and HTTP APIs). Off: every call is refused with a plain sentence.
    network_gateways_enabled: bool = False
    # Elastic Load Balancing (application load balancers, target groups, listeners and rules).
    network_balancers_enabled: bool = False
    # Route 53 hosted zones and record sets, answered by our DNS server.
    network_dns_enabled: bool = False
    # ACM certificates, issued by our authority (or by its ACME server when that is set).
    network_certificates_enabled: bool = False
    # The port of our own proxy for gateways and load balancers, on 127.0.0.1 only.
    network_proxy_port: int = Field(default=8450, ge=1024, le=65535)
    # The port of our own DNS server for zones, on 127.0.0.1 only (UDP and TCP).
    network_dns_port: int = Field(default=8453, ge=1024, le=65535)
    # The end of the names our gateways and load balancers get: `<name>.<region>.elb.<suffix>`.
    network_dns_suffix: str = Field(default="local", pattern=r"^[a-z0-9][a-z0-9.-]{0,60}$")
    # How many days a certificate of our authority lasts.
    network_certificate_days: int = Field(default=90, ge=1, le=397)


@lru_cache(maxsize=1)
def network_settings() -> NetworkSettings:
    return NetworkSettings()
