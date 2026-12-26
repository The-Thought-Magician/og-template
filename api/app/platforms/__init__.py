"""Outside platforms. Each one is a single file in the folder of its feature.

A setting picks the file by name, such as EMAIL_PROVIDER=resend, and only that file is loaded.
"""

import base64
import re
from dataclasses import dataclass
from importlib import import_module
from importlib.util import find_spec
from types import ModuleType
from typing import Any, Literal, Self

import httpx
from pydantic import ValidationError
from pydantic_settings import BaseSettings, SettingsConfigDict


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


class PlatformSettings(BaseSettings):
    """A platform's settings. An empty value counts as not set."""

    model_config = SettingsConfigDict(env_file=".env", extra="ignore", env_ignore_empty=True)

    @classmethod
    def read(cls) -> Self:
        return cls(**{})


def basic(user: str, password: str) -> str:
    return "Basic " + base64.b64encode(f"{user}:{password}".encode()).decode()


def load(feature: str, name: str) -> ModuleType:
    path = f"app.platforms.{feature}.{name}"
    if not re.fullmatch(r"[a-z][a-z0-9_]*", name) or find_spec(path) is None:
        raise ValueError(f"There is no {feature} platform called {name!r}.")
    return import_module(path)


def connect[S](feature: str, name: str, http: httpx.AsyncClient, kind: type[S]) -> S:
    """Connect the platform. `kind` is the interface the feature expects, such as Sender."""
    try:
        return load(feature, name).connect(http)
    except ValidationError as error:
        # Only the names are shown: a value could be a key.
        names = sorted({str(item["loc"][-1]).upper() for item in error.errors()})
        raise ValueError(f"Set these {feature} settings: {', '.join(names)}.") from None


def read_answer(platform: str, response: httpx.Response, *path: str | int) -> object:
    """Read one value of a JSON answer by its keys. Another shape is a PlatformError."""
    try:
        value: Any = response.json()
        for key in path:
            value = value[key]
    except (ValueError, LookupError, TypeError):
        raise PlatformError(platform, response.status_code, "unexpected_answer") from None
    return value


def _error_name(response: httpx.Response, known: tuple[str, ...]) -> str | None:
    if not known:
        return None
    try:
        name = response.json()["name"]
    except (ValueError, KeyError, TypeError):
        return None
    return name if name in known else None


async def call(
    platform: str,
    http: httpx.AsyncClient,
    request: httpx.Request,
    known_codes: tuple[str, ...] = (),
) -> httpx.Response:
    """`known_codes` are error names to keep from a refusal. Nothing else of its body is kept."""
    try:
        response = await http.send(request)
    except httpx.HTTPError as error:
        # An httpx error can hold the address or key from the request, so only its type is kept.
        raise PlatformError(platform, code=type(error).__name__) from None
    if not response.is_success:
        raise PlatformError(platform, response.status_code, _error_name(response, known_codes))
    return response
