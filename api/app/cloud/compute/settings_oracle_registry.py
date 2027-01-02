"""Settings of the OCIR management calls (Artifacts container repositories), see
docs/cloud/compute-oracle-registry.md.

Every value is off or safe by default. The calls are refused until ORACLE_REGISTRY_ENABLED is true.
"""

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class OracleRegistrySettings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore", env_ignore_empty=True)

    # Off until true: every call of the repository management is refused with a plain sentence.
    oracle_registry_enabled: bool = False
    # Repositories kept at once on this machine, over all clouds of the shared registry store.
    oracle_registry_max_repos: int = Field(default=200, ge=1, le=10000)
    # The tenancy namespace this machine shows in a repository's name. A repository is
    # `namespace/name`.
    oracle_registry_namespace: str = Field(default="local", min_length=1, max_length=64)
