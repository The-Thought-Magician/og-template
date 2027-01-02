"""Settings of our own error tracking, see docs/deploy/errors.md.

Off until ERRORS_ENABLED is true. The owner is the one email that may read the errors screens.
"""

from pydantic import Field, PositiveInt
from pydantic_settings import BaseSettings, SettingsConfigDict


class ErrorsSettings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore", env_ignore_empty=True)

    # Turns on the app's own error tracking. Off until true.
    errors_enabled: bool = False
    # The one email that may read the error screens. Empty means no one may.
    errors_owner_email: str | None = None
    # The largest error report request body as sent, in bytes.
    errors_max_body_bytes: PositiveInt = 1_000_000
    # The largest error report body after it is unpacked, in bytes.
    errors_max_inflated_bytes: PositiveInt = 10_000_000
    # Events a project may send in a minute, in each server process.
    errors_events_a_minute: int = Field(default=600, ge=0)
    # The newest events kept for each group. Older ones are removed when a new one comes.
    errors_keep_per_group: int = Field(default=20, ge=1)
    # Days an error event is kept; the worker then removes it, and groups left empty.
    errors_retention_days: int = Field(default=90, ge=1)
    # Also send each accepted envelope to this Sentry DSN, such as sentry.io or a self-hosted
    # Sentry. Empty means off. See docs/deploy/errors.md "Sentry as a platform".
    errors_forward_dsn: str = ""
    # The public address of this server, so that the screens can show each project's DSN.
    errors_public_url: str | None = None

    @property
    def owner(self) -> str | None:
        if self.errors_enabled and self.errors_owner_email:
            return self.errors_owner_email.strip().lower()
        return None
