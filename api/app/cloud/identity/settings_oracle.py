"""Settings of the Oracle IAM calls. Off by default: with `enabled` false, every call is refused.

The app's Settings holds one of these as `identity_oracle`, so the values come from the
environment as `CLOUD_IDENTITY_ORACLE_<NAME>`, as the other settings do.
"""

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class IdentityOracleSettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="CLOUD_IDENTITY_ORACLE_",
        env_file=".env",
        extra="ignore",
        env_ignore_empty=True,
    )

    # Off until the owner switches it on; then the calls of this file answer.
    enabled: bool = False
    # Wrong TOTP codes in a row that lock a device, a count.
    lock_failures: int = Field(default=10, ge=1, le=100)
    # Minutes a device stays locked after too many wrong TOTP codes.
    lock_minutes: int = Field(default=15, ge=1, le=1440)
    # Days an auth token lasts. The cloud's own default is not confirmed (see the docs).
    auth_token_days: int = Field(default=180, ge=1, le=3650)
    # The most statements in one policy, a count.
    policy_statements_max: int = Field(default=100, ge=1, le=1000)
    # The most characters in one policy statement.
    policy_statement_chars: int = Field(default=2000, ge=1, le=10000)
