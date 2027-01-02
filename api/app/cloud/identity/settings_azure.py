"""Settings of the Entra identity calls: the Microsoft Graph users, groups and apps on this server,
and the sign-in of people.

The server reads them as part of Settings. Every default is off or the safe value.
"""

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class IdentityAzureSettings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore", env_ignore_empty=True)

    # Turns the mailing of Entra codes on; false sends none, and the authenticator app works.
    identity_azure_email: bool = False
    # On: every sign-in of a person asks for a second step (an authenticator code or a mail code).
    identity_azure_second_step: bool = True
    # Wrong passwords or codes in a row that lock a person for a while.
    identity_azure_lock_tries: int = Field(default=5, ge=1, le=100)
    # Minutes a person stays locked, and the span in which wrong tries are counted.
    identity_azure_lock_minutes: int = Field(default=15, ge=1, le=1440)
    # How long a mail code works, in minutes.
    identity_azure_code_minutes: int = Field(default=10, ge=1, le=60)
    # How long a refresh token works, in days. Entra sets no lifetime in the docs we read; this is
    # ours.
    identity_azure_refresh_days: int = Field(default=90, ge=1, le=365)
