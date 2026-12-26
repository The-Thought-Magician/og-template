"""Sign-in with a provider. A platform file has PLATFORM and `connect(id) -> Provider | None`.

The file is only loaded when its client id and secret are set.
"""

from dataclasses import dataclass
from typing import Protocol

import httpx
from pydantic import TypeAdapter, ValidationError

from app.platforms import Platform, PlatformError


@dataclass(frozen=True)
class Profile:
    subject: str
    email: str
    email_verified: bool


class Provider(Protocol):
    PLATFORM: Platform
    id: str

    def authorize_url(self, state: str, challenge: str, redirect_uri: str) -> str: ...

    async def profile(
        self, http: httpx.AsyncClient, code: str, verifier: str, redirect_uri: str
    ) -> Profile:
        """Raises PlatformError when the provider refused or sent an answer that is not expected."""
        ...


def parse[T](platform: str, shape: TypeAdapter[T], response: httpx.Response) -> T:
    try:
        return shape.validate_json(response.content)
    except ValidationError:
        # The answer is left out of the error on purpose: it holds personal data.
        raise PlatformError(platform) from None
