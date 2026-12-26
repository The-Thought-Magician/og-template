"""Outside platforms. Each one is a single file in the folder of its feature.

A setting picks the file by name, such as EMAIL_PROVIDER=resend, and only that file is loaded.
"""

import base64
import re
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass
from importlib import import_module
from importlib.util import find_spec
from types import ModuleType
from typing import Any, Literal, Self
from urllib.parse import urlsplit

import httpx
from pydantic import ValidationError, ValidationInfo, field_validator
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

    @field_validator("*", mode="before")
    @classmethod
    def _from_the_secrets_platform(cls, value: object, info: ValidationInfo) -> object:
        """`secret://name` in any platform setting is read from SECRETS_PROVIDER."""
        if not isinstance(value, str) or not value.startswith("secret://"):
            return value
        # app.secrets imports this module.
        from app import secrets

        return secrets.resolve(str(info.field_name).upper(), value.removeprefix(secrets.PREFIX))

    @classmethod
    def read(cls) -> Self:
        return cls(**{})


def basic(user: str, password: str) -> str:
    return "Basic " + base64.b64encode(f"{user}:{password}".encode()).decode()


def secure_address(value: str) -> str:
    """An address from a setting: https, or http on this machine. The value is never echoed."""
    try:
        url = urlsplit(value)
        local = url.scheme == "http" and url.hostname in ("localhost", "127.0.0.1")
        if url.hostname and (url.scheme == "https" or local):
            return value.rstrip("/")
    except ValueError:
        pass
    raise ValueError("This address must use https, except on localhost.")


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


def short_code(response: httpx.Response, *paths: tuple[str, ...]) -> str | None:
    """A platform's error code from a JSON answer. Anything that could be a sentence is left."""
    for path in paths:
        try:
            value: Any = response.json()
            for key in path:
                value = value[int(key) if isinstance(value, list) else key]
        except (ValueError, LookupError, TypeError):
            continue
        if re.fullmatch(r"[A-Za-z0-9_.-]{1,64}", str(value)):
            return str(value)
    return None


async def stream_lines(
    platform: str,
    http: httpx.AsyncClient,
    request: httpx.Request,
    code_in: Callable[[httpx.Response], str | None] | None = None,
) -> AsyncIterator[str]:
    """`call` for an answer that arrives line by line."""
    try:
        response = await http.send(request, stream=True)
    except httpx.HTTPError as error:
        raise PlatformError(platform, code=type(error).__name__) from None
    try:
        if not response.is_success:
            await response.aread()
            code = code_in(response) if code_in else None
            raise PlatformError(platform, response.status_code, code)
        async for line in response.aiter_lines():
            yield line
    except httpx.HTTPError as error:
        raise PlatformError(platform, response.status_code, type(error).__name__) from None
    finally:
        await response.aclose()


async def call(
    platform: str,
    http: httpx.AsyncClient,
    request: httpx.Request,
    code_in: Callable[[httpx.Response], str | None] | None = None,
) -> httpx.Response:
    """`code_in` picks the platform's short error code out of a refusal, never its message."""
    try:
        response = await http.send(request)
    except httpx.HTTPError as error:
        # An httpx error can hold the address or key from the request, so only its type is kept.
        raise PlatformError(platform, code=type(error).__name__) from None
    if not response.is_success:
        code = code_in(response) if code_in else None
        raise PlatformError(platform, response.status_code, code)
    return response
