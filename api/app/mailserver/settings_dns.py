"""Settings of the DNS step (app/mailserver/dns_step.py), which publishes the records of a domain.

The step does nothing unless MAILSERVER_DNS_PROVIDER names a DNS platform, such as namecheap.
The platform's own settings (its key and address) are read by that platform, as for any other.
"""

from pydantic_settings import BaseSettings, SettingsConfigDict


class DnsStepSettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env", env_prefix="MAILSERVER_DNS_", extra="ignore", env_ignore_empty=True
    )

    # A DNS platform in app/platforms/dns, such as namecheap. Empty refuses the step.
    provider: str = ""
