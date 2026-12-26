"""AWS Systems Manager Parameter Store. A SecureString is asked for decrypted."""

from dataclasses import dataclass

import httpx
from pydantic import SecretStr

from app.platforms import Platform, PlatformSettings, read_answer
from app.platforms.secrets import Secrets
from app.platforms.secrets.aws_secrets import Json

PLATFORM = Platform(
    name="AWS Parameter Store",
    kind="devops",
    docs="https://docs.aws.amazon.com/systems-manager/latest/APIReference/API_GetParameter.html",
    tested="fake",
)


class Settings(PlatformSettings):
    aws_ssm_region: str
    aws_ssm_access_key_id: SecretStr
    aws_ssm_secret_access_key: SecretStr
    aws_ssm_session_token: SecretStr | None = None


@dataclass(frozen=True)
class ParameterStore:
    api: Json

    async def read(self, name: str) -> str:
        response = await self.api.send("GetParameter", {"Name": name, "WithDecryption": True})
        return str(read_answer(PLATFORM.name, response, "Parameter", "Value"))

    async def names(self) -> list[str]:
        return await self.api.names("DescribeParameters", "Parameters")


def connect(http: httpx.AsyncClient) -> Secrets:
    settings = Settings.read()
    return ParameterStore(
        Json(
            PLATFORM.name,
            http,
            "ssm",
            settings.aws_ssm_region,
            "AmazonSSM",
            settings.aws_ssm_access_key_id,
            settings.aws_ssm_secret_access_key,
            settings.aws_ssm_session_token,
        )
    )
