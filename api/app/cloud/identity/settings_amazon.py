"""Settings of Amazon Cognito on this machine. Every value has an off or a safe default.

Codes (sign-up, password reset, attribute checks) are mailed only when IDENTITY_AMAZON_EMAIL is
true, and then through the app's mail sender. Without it, a call that needs to send a code is
refused with a plain sentence, so no user is left waiting for mail that is never sent.
"""

import functools

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class IdentityAmazonSettings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore", env_ignore_empty=True)

    # Codes by mail, through the app's mail sender. Off: such calls are refused.
    identity_amazon_email: bool = False
    # How long a code lasts, in minutes.
    identity_amazon_code_minutes: int = Field(default=15, ge=1, le=1440)
    # Wrong tries in a row before a user is locked for a while.
    identity_amazon_lock_tries: int = Field(default=5, ge=1, le=100)
    # Minutes a user stays locked after too many wrong tries.
    identity_amazon_lock_minutes: int = Field(default=15, ge=1, le=1440)
    # How long a refresh token lasts, in days. Access and ID tokens last one hour.
    identity_amazon_refresh_days: int = Field(default=30, ge=1, le=3650)
    # The most user pools and identity pools one key may hold. 0 means none.
    identity_amazon_pool_limit: int = Field(default=20, ge=0, le=10000)


@functools.cache
def amazon_settings() -> IdentityAmazonSettings:
    """Read once, as the app reads its settings. Tests clear it with `cache_clear()`."""
    return IdentityAmazonSettings()
