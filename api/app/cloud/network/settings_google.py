"""Settings of the network part for Google Cloud: API Gateway, Compute load balancing (the global
external Application Load Balancer and its backends), Cloud DNS and Certificate Manager. Each
service is off until the owner turns it on. Read them with `google_network_settings()`, which is
cached; tests replace it."""

from functools import lru_cache

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class GoogleNetworkSettings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore", env_ignore_empty=True)

    # API Gateway (apis, configs and gateways). Off: every call is refused with a plain sentence.
    google_network_gateways_enabled: bool = False
    # Compute load balancing: forwarding rules, target proxies, URL maps, backend services,
    # network endpoint groups and health checks. Off: refused with a plain sentence.
    google_network_balancers_enabled: bool = False
    # Cloud DNS managed zones, record sets and changes, answered by our DNS server.
    google_network_dns_enabled: bool = False
    # Certificate Manager certificates, maps and entries, from our authority or self-managed.
    google_network_certificates_enabled: bool = False
    # Plain HTTP and loopback or private addresses as targets. Off: only public HTTPS targets,
    # as for push addresses. Turn on only on a machine where the targets are ours.
    google_network_local_targets: bool = False
    # The name server our zones list in their NS records; the owner points it at this machine.
    google_network_name_server: str = Field(default="ns1.local.", max_length=253)
    # How many days a certificate of our authority lasts.
    google_network_certificate_days: int = Field(default=90, ge=1, le=397)
    # The largest document a client may send, in bytes.
    google_network_max_document_bytes: int = Field(default=1_048_576, ge=1024, le=8_388_608)
    # The most record sets in one DNS zone, a count.
    google_network_max_rrsets_per_zone: int = Field(default=10_000, ge=1, le=100_000)


@lru_cache(maxsize=1)
def google_network_settings() -> GoogleNetworkSettings:
    return GoogleNetworkSettings()
