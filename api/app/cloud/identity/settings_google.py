"""Settings of the Google Identity Platform calls. Every default is off or the safe value."""

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class IdentityGoogleSettings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore", env_ignore_empty=True)

    # Off: every Identity Platform call is refused with a plain sentence.
    identity_google_enabled: bool = False
    # Off: codes for resetting a password, verifying an email and email sign-in are not mailed.
    # They are still made, and the admin calls still return them.
    identity_google_email: bool = False
    # Where the links in the mail go. Empty means our own public address.
    identity_google_link_base: str | None = None
    # Wrong passwords or codes in a row that lock an account for a while.
    identity_google_lock_tries: int = Field(default=5, ge=1, le=100)
    # Minutes an account stays locked, and the span in which wrong tries are counted.
    identity_google_lock_minutes: int = Field(default=15, ge=1, le=1440)
    # How long a code from a mail or an admin link works, in minutes.
    identity_google_code_minutes: int = Field(default=60, ge=1, le=10080)
