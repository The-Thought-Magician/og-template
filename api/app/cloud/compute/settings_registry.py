"""Settings of the image registries: Amazon ECR, Google Artifact Registry, and the OCI distribution
API they share.

Every value is off or safe by default. The registries stay off until REGISTRY_ENABLED is true: every
call is refused
with a plain sentence until then. See docs/cloud/compute-registry.md.
"""

import functools

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class RegistrySettings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore", env_ignore_empty=True)

    # Off until true: the data plane under /v2/ and the cloud calls of the registries are refused.
    registry_enabled: bool = False
    # The address the registry is reached at, as the cloud's clients see it. Docker needs it for
    # `proxyEndpoint`.
    registry_base_url: str = "http://127.0.0.1:8000"
    # The fixed fake 12-digit account number that ECR answers with.
    registry_account_id: str = Field(default="000000000000", pattern=r"^[0-9]{12}$")
    # The region name that ECR puts in its ARNs, such as us-east-1.
    registry_region: str = Field(default="us-east-1", pattern=r"^[a-z]{2}(-[a-z]+)+-\d$")
    # One blob is kept in the database row, so its cap is the cap of a row of the data. Layers above
    # it are refused.
    registry_max_blob_mb: int = Field(default=256, ge=1, le=1024)
    # One manifest is kept as text. The OCI spec leaves no size; this cap keeps a row small.
    registry_max_manifest_kb: int = Field(default=4096, ge=1, le=65536)
    # Repositories a machine holds, counted over all keys.
    registry_max_repos: int = Field(default=200, ge=1, le=10000)
    # A token for docker push or pull lasts this long, as ECR's tokens do (12 hours).
    registry_token_hours: int = Field(default=12, ge=1, le=24)
    # Items in one page of a list.
    registry_page_size: int = Field(default=100, ge=1, le=1000)
    # An open blob upload that has had no chunk for this many hours is dropped with its bytes.
    registry_upload_hours: int = Field(default=24, ge=1, le=168)

    @field_validator("registry_base_url")
    @classmethod
    def _http_address(cls, value: str) -> str:
        """The address is a web address without a path, so that the clients can join their paths to
        it."""
        if not value.startswith(("http://", "https://")) or value.endswith("/") or len(value) > 255:
            raise ValueError(
                "REGISTRY_BASE_URL is a http or https address with no path and no slash at the end."
            )
        return value


@functools.cache
def registry_settings() -> RegistrySettings:
    """The settings, read once when the part first needs them. Tests clear it with
    `registry_settings.cache_clear()`."""
    return RegistrySettings()
