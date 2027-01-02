"""Settings of OCI DevOps, see docs/cloud/compute-oracle-devops.md.

Every value is off or safe by default. With ORACLE_DEVOPS_ENABLED false, every call is refused with
a plain sentence.
"""

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class OracleDevopsSettings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore", env_ignore_empty=True)

    # Off until true. DevOps projects, pipelines and stages are kept only while it is on.
    oracle_devops_enabled: bool = False
    # The most DevOps projects this machine keeps, a count.
    oracle_devops_max_projects: int = Field(default=50, ge=1, le=1000)
    # The most build pipelines this machine keeps, a count.
    oracle_devops_max_pipelines: int = Field(default=200, ge=1, le=5000)
    # The most build pipeline stages this machine keeps, a count.
    oracle_devops_max_stages: int = Field(default=500, ge=1, le=10000)
