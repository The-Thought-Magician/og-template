"""Settings of certificates from an ACME server (RFC 8555), shared by the four clouds' certificate
calls. Off by default: with no address, every certificate comes from our own authority, as before.
Read with `acme_settings()`, which is cached; tests replace it."""

from functools import lru_cache
from typing import Literal

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class AcmeSettings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore", env_ignore_empty=True)

    # The https address of the ACME directory, for example the one of a public certificate
    # authority. Empty: no ACME, and certificates come from our own authority.
    network_acme_directory: str | None = Field(default=None, max_length=2048)
    # The contact address sent to the ACME server with the account. Empty: none is sent.
    network_acme_email: str | None = Field(default=None, max_length=254)
    # How the name is proved. `http-01`: the answer is served on port 80 of the name, at
    # /.well-known/acme-challenge/<token>. `dns-01`: a TXT record is published at
    # _acme-challenge.<name>.
    network_acme_challenge: Literal["http-01", "dns-01"] = "http-01"
    # Seconds between two checks of an order or a challenge. Tests set 0.
    network_acme_poll_seconds: float = Field(default=2.0, ge=0.0, le=60.0)
    # The full name of a Certificate Manager trust config, for example
    # projects/P/locations/L/trustConfigs/N. Its anchors and intermediates are then the only
    # certificates the ACME client trusts for the directory's https. Empty: the machine's CA list.
    network_acme_trust_config: str | None = Field(default=None, max_length=300)


@lru_cache(maxsize=1)
def acme_settings() -> AcmeSettings:
    return AcmeSettings()
