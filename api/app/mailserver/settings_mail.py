"""Settings of our own mail server (app/mailserver). Off unless MAILSERVER_ENABLED=true.

Every listener binds to MAILSERVER_HOST, which is 127.0.0.1 by default, and uses high ports.
The owner moves them to 25, 587 and 465 when the DNS and the firewall are ready.
"""

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class MailserverSettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env", env_prefix="MAILSERVER_", extra="ignore", env_ignore_empty=True
    )

    # Turns the mail server on. Off until true; with it off, nothing listens.
    enabled: bool = False
    # The address the mail server's ports listen on. 127.0.0.1 keeps them on this machine.
    host: str = "127.0.0.1"
    # The name the server announces in its banner and in Received headers. Set by the owner.
    hostname: str = "localhost"
    # Port 25 takes mail from other servers (MX). Only local addresses are accepted here.
    smtp_port: int = Field(default=2525, ge=1, le=65535)
    # The port where signed-in users send mail with STARTTLS; 587 in the usual setup.
    submission_port: int = Field(default=2587, ge=1, le=65535)
    # The port for sending mail over TLS from the start (465); needs the certificate files.
    submissions_port: int = Field(default=2465, ge=1, le=65535)
    # The path of the TLS certificate file; empty means no TLS.
    tls_cert_file: str = ""
    # The path of the TLS private key file; empty means no TLS.
    tls_key_file: str = ""
    # Fernet key that encrypts the DKIM private keys in the database. Without it no key is made.
    key_secret: SecretStr | None = None
    # Comma list of DNS server IPs. Empty reads the system's /etc/resolv.conf.
    dns_servers: str = ""
    # Empty sends each message straight to the recipient's MX. Otherwise this smarthost is used.
    relay_host: str = ""
    # The port of the smarthost named in RELAY_HOST.
    relay_port: int = Field(default=587, ge=1, le=65535)
    # The user name for the smarthost; empty means no sign-in.
    relay_user: str = ""
    # The password for the smarthost; unset means no sign-in.
    relay_password: SecretStr | None = None
    # The largest message the server accepts, in bytes.
    max_message_bytes: int = Field(default=25_000_000, gt=0)
    # The mail storage a new account gets, in bytes.
    account_quota_bytes: int = Field(default=1_000_000_000, gt=0)
    # The most messages one account may send in an hour, a count.
    sends_per_hour: int = Field(default=200, gt=0)
    # The most open connections on one SMTP port, a count.
    max_connections: int = Field(default=50, gt=0)
    # Open connections from one address at a time, so one client cannot take every slot.
    max_connections_per_ip: int = Field(default=10, gt=0)
    # Greylisting: a new sender from an unknown network waits this long before it is let in.
    greylisting: bool = True
    # Seconds a new sender must wait before a retry is let in; 0 means no wait.
    greylist_seconds: int = Field(default=300, ge=0)
    # Hours after the first try within which the retry must come, or the wait starts again.
    greylist_expire_hours: int = Field(default=4, gt=0)
    # The spam score at or above which a message goes to Junk.
    junk_score: float = 5.0
    # The spam score at or above which a message is refused.
    reject_score: float = 10.0
    # Outbound mail is retried for this many days, then the sender gets a failure notice.
    give_up_days: int = Field(default=5, gt=0)
    # Wrong passwords in a row that lock a mail account, a count.
    max_failed_logins: int = Field(default=10, gt=0)
    # Minutes a mail account stays locked after too many wrong passwords.
    lockout_minutes: int = Field(default=15, gt=0)
