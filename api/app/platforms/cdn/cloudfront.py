"""Amazon CloudFront: an invalidation of paths in one distribution."""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from urllib.parse import quote
from uuid import uuid4
from xml.sax.saxutils import escape

import httpx
from pydantic import SecretStr

from app.platforms import Platform, PlatformSettings, call
from app.platforms.aws import sign
from app.platforms.cdn import Purger, path_of

PLATFORM = Platform(
    name="Amazon CloudFront",
    kind="devops",
    docs="https://docs.aws.amazon.com/cloudfront/latest/APIReference/API_CreateInvalidation.html",
    tested="fake",
)


class Settings(PlatformSettings):
    cloudfront_distribution_id: str
    cloudfront_access_key_id: SecretStr
    cloudfront_secret_access_key: SecretStr
    cloudfront_session_token: SecretStr | None = None


@dataclass(frozen=True)
class CloudFront:
    http: httpx.AsyncClient
    settings: Settings

    async def purge(self, urls: Sequence[str]) -> None:
        settings = self.settings
        url = (
            "https://cloudfront.amazonaws.com/2020-05-31/distribution/"
            f"{quote(settings.cloudfront_distribution_id, safe='')}/invalidation"
        )
        items = "".join(f"<Path>{escape(path_of(one))}</Path>" for one in urls)
        content = (
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<InvalidationBatch xmlns="http://cloudfront.amazonaws.com/doc/2020-05-31/">'
            # A repeated call with the same reference is not done twice.
            f"<CallerReference>{uuid4()}</CallerReference>"
            f"<Paths><Items>{items}</Items><Quantity>{len(urls)}</Quantity></Paths>"
            "</InvalidationBatch>"
        ).encode()
        headers = {"Content-Type": "application/xml"}
        session = settings.cloudfront_session_token
        headers |= sign(
            "POST",
            httpx.URL(url),
            headers,
            content,
            access_key=settings.cloudfront_access_key_id.get_secret_value(),
            secret_key=settings.cloudfront_secret_access_key.get_secret_value(),
            # CloudFront is one service for all regions, signed as us-east-1.
            region="us-east-1",
            service="cloudfront",
            when=datetime.now(UTC),
            session_token=session.get_secret_value() if session else None,
        )
        request = self.http.build_request("POST", url, content=content, headers=headers)
        await call(PLATFORM.name, self.http, request)


def connect(http: httpx.AsyncClient) -> Purger:
    return CloudFront(http, Settings.read())
