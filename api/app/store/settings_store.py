"""Settings of the app store. Off until STORE_ENABLED is true. See docs/store.md."""

from functools import cache
from typing import Self

from pydantic import Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class StoreSettings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore", env_ignore_empty=True)

    # Turns the store on. Off until true; it also needs STORE_KEY.
    store_enabled: bool = False
    # How many apps may be installed at once.
    store_max_installs: int = Field(default=3, ge=1, le=50)
    # The memory all installed apps may use together, in megabytes.
    store_memory_mb: int = Field(default=4096, ge=512, le=262144)
    # The first port on 127.0.0.1 that an app may be given; each app takes the next free one.
    # The container driver takes its ports from CONTAINER_PORT_MIN to CONTAINER_PORT_MAX (20000 to
    # 29999 by default).
    store_first_port: int = Field(default=20000, ge=1024, le=65000)
    # Seals the secrets made at install. Required when the store is on.
    store_key: SecretStr = SecretStr("")

    @model_validator(mode="after")
    def key_when_on(self) -> Self:
        if self.store_enabled and not self.store_key.get_secret_value():
            raise ValueError("STORE_KEY must be set when STORE_ENABLED is true.")
        return self


@cache
def store_settings() -> StoreSettings:
    return StoreSettings()
