"""Where an Azure mail or AI call goes, read from its path and its method.

The path is decoded only to compare it. Nothing from it is put into SQL, a shell line or a file
name; a deployment name must match NAME first, and an operation id must be a UUID.
"""

import re
import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Literal
from urllib.parse import unquote

Kind = Literal[
    "send", "operation", "chat", "chat_v1", "responses", "stored", "not_built", "unknown"
]
MAIL_SEND = "/emails:send"
MAIL_OPERATION = "/emails/operations/"
OPENAI = "/openai/"
NAME = re.compile(r"[A-Za-z0-9._-]{1,64}")


@dataclass(frozen=True)
class Route:
    kind: Kind
    method: str
    api_version: str | None = None
    deployment: str | None = None
    operation_id: str | None = None


def decoded(raw_path: str) -> str:
    return unquote(raw_path)


def matches(raw_path: str) -> bool:
    """Whether the path is one of the Azure mail or AI calls."""
    path = decoded(raw_path)
    return path == MAIL_SEND or path.startswith((MAIL_OPERATION, OPENAI))


def is_mail(raw_path: str) -> bool:
    """Whether the path is a mail call, which Azure answers in its own error shape."""
    path = decoded(raw_path)
    return path == MAIL_SEND or path.startswith(MAIL_OPERATION)


def read(raw_path: str, method: str, query: Mapping[str, str]) -> Route:
    path = decoded(raw_path)
    version = query.get("api-version")
    if path == MAIL_SEND:
        return Route("send", method, version)
    if path.startswith(MAIL_OPERATION):
        return _operation(path, method, version)
    return _openai(path, method, version)


def _operation(path: str, method: str, version: str | None) -> Route:
    text = path[len(MAIL_OPERATION) :]
    try:
        uuid.UUID(text)
    except ValueError:
        return Route("unknown", method, version)
    return Route("operation", method, version, operation_id=text)


def _openai(path: str, method: str, version: str | None) -> Route:
    parts = path.split("/")
    if len(parts) == 6 and parts[2] == "deployments" and parts[4:] == ["chat", "completions"]:
        if NAME.fullmatch(parts[3]):
            return Route("chat", method, version, deployment=parts[3])
        return Route("unknown", method, version)
    if path == "/openai/v1/chat/completions":
        return Route("chat_v1", method, version)
    if path == "/openai/v1/responses":
        return Route("responses", method, version)
    if path.startswith("/openai/v1/responses/"):
        return Route("stored", method, version)
    if path.startswith(("/openai/deployments/", "/openai/v1/")):
        return Route("not_built", method, version)
    return Route("unknown", method, version)
