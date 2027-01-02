"""Settings of the IMAP and ManageSieve listeners. They sit beside the MAILSERVER_* settings.

The listeners start only when MAILSERVER_ENABLED=true. They bind to MAILSERVER_HOST, which is
127.0.0.1 by default. A plain-text login is refused unless MAILSERVER_IMAP_PLAIN_LOGIN is true,
because a password sent in the clear can be read on the network. That switch is an owner decision.
"""

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class ImapSettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env", env_prefix="MAILSERVER_", extra="ignore", env_ignore_empty=True
    )

    # The TCP port the IMAP server listens on, from 1 to 65535.
    imap_port: int = Field(default=2143, ge=1, le=65535)
    # Port 993 in the usual setup. It starts with TLS, so it needs the certificate files.
    imaps_port: int = Field(default=2993, ge=1, le=65535)
    # The TCP port the ManageSieve server listens on, from 1 to 65535.
    managesieve_port: int = Field(default=2190, ge=1, le=65535)
    # True allows a login without TLS on IMAP and ManageSieve; false refuses it.
    imap_plain_login: bool = False
    # The most open connections on one IMAP or ManageSieve listener, a count.
    imap_max_connections: int = Field(default=100, gt=0)
    # Open IMAP or ManageSieve connections from one address at a time.
    imap_max_connections_per_ip: int = Field(default=10, gt=0)
    # The largest literal a client may send, such as an APPEND message.
    imap_max_literal_bytes: int = Field(default=25_000_000, gt=0)
    # An IDLE that lasts this long is ended by the server. Clients re-issue it.
    imap_idle_minutes: float = Field(default=25.0, gt=0)
    # How often an IDLE connection looks for changes in its account.
    imap_poll_seconds: float = Field(default=2.0, gt=0)
    # Messages expunged more than this many days ago are no longer reported to QRESYNC clients.
    expunge_history_days: int = Field(default=30, gt=0)
    # The largest Sieve script a client may store, in bytes.
    sieve_max_script_bytes: int = Field(default=65_536, gt=0, le=1_048_576)
