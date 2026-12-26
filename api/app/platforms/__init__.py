"""Outside platforms. Each one is a single file in the folder of its feature.

A setting picks the file by name, such as EMAIL_PROVIDER=resend, and only that file is loaded.
"""

import re
from dataclasses import dataclass
from importlib import import_module
from importlib.util import find_spec
from types import ModuleType
from typing import Literal

import httpx
from pydantic_settings import BaseSettings


@dataclass(frozen=True)
class Platform:
    name: str
    kind: Literal["frontend", "backend", "devops"]
    docs: str
    # "live" only after a real call to the platform succeeded, with the date in the pull request.
    tested: Literal["live", "fake"]


class PlatformError(Exception):
    """The platform refused or did not answer. Never holds keys or personal data."""

    def __init__(
        self, platform: str, http_status: int | None = None, code: str | None = None
    ) -> None:
        super().__init__(platform, http_status, code)
        self.platform = platform
        self.http_status = http_status
        self.code = code


def read_settings[T: BaseSettings](settings: type[T]) -> T:
    """Read a platform's settings from the environment and its .env file."""
    return settings(**{})


def load(feature: str, name: str) -> ModuleType:
    path = f"app.platforms.{feature}.{name}"
    if not re.fullmatch(r"[a-z][a-z0-9_]*", name) or find_spec(path) is None:
        raise ValueError(f"There is no {feature} platform called {name!r}.")
    return import_module(path)


async def call(platform: str, http: httpx.AsyncClient, request: httpx.Request) -> httpx.Response:
    try:
        response = await http.send(request)
    except httpx.HTTPError as error:
        raise PlatformError(platform) from error
    if not response.is_success:
        raise PlatformError(platform, response.status_code)
    return response
