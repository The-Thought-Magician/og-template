"""Settings of the Azure Functions calls, see docs/cloud/compute-azure.md.

Every value is off or safe by default. With CLOUD_AZURE_FUNCTIONS false, every call is refused,
and nothing is written.
"""

from functools import lru_cache

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class AzureFunctionsSettings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore", env_ignore_empty=True)

    # Off until true: every function app call is refused with a plain sentence.
    cloud_azure_functions: bool = False
    # Most function apps in all subscriptions of this machine.
    cloud_azure_functions_max_apps: int = Field(default=50, ge=1, le=1000)
    # Most functions in one app.
    cloud_azure_functions_max_functions: int = Field(default=200, ge=1, le=5000)
    # Most keys in one scope (the host, or one function).
    cloud_azure_functions_max_keys: int = Field(default=50, ge=1, le=500)


@lru_cache(maxsize=1)
def azure_functions_settings() -> AzureFunctionsSettings:
    return AzureFunctionsSettings()
