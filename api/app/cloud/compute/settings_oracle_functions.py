"""Settings of the Oracle Functions part, see docs/cloud/compute-oracle.md.

Every value is off or safe by default. The whole service answers with a refusal until
ORACLE_FUNCTIONS_ENABLED is true, and an invocation also needs CLOUD_RUN_CONTAINERS.
"""

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class FunctionsSettings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore", env_ignore_empty=True)

    # Off until true: every call is refused with 503 and nothing is stored.
    oracle_functions_enabled: bool = False
    # The most function applications on this server, a count.
    oracle_functions_max_apps: int = Field(default=20, ge=1, le=1000)
    # The most functions in one application, a count.
    oracle_functions_max_per_app: int = Field(default=50, ge=1, le=1000)
    # The port a function's image listens on inside its container. Not confirmed by the SDK.
    oracle_functions_port: int = Field(default=8080, ge=1, le=65535)
    # How long an invocation waits for the container to answer on its port, in seconds.
    oracle_functions_start_wait_s: int = Field(default=20, ge=1, le=120)
