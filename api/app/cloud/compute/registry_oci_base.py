"""Shared pieces of the OCI distribution routes: the call's context, the repository a name means,
and the responses.

A route gets a `Ctx` with the session, the caller's grant and the settings. `target` finds the
repository of a name and
checks that the grant may use it, for the action of the route. Every check happens before a row is
read or written.
"""

import hashlib
import json
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession
from starlette.responses import Response

from app.cloud.compute import registry_store as store
from app.cloud.compute.registry_errors import Fault
from app.cloud.compute.registry_names import check_name
from app.cloud.compute.registry_tokens import Grant, need
from app.cloud.compute.settings_registry import RegistrySettings
from app.cloud.compute.tables_registry import RegistryRepository

DIST_VERSION = {"Docker-Distribution-API-Version": "registry/2.0"}
OCTET = "application/octet-stream"


@dataclass(frozen=True)
class Ctx:
    session: AsyncSession
    grant: Grant
    settings: RegistrySettings
    now: datetime
    base: str  # the registry's address, with no slash at the end


def digest_of(data: bytes) -> str:
    return "sha256:" + hashlib.sha256(data).hexdigest()


async def target(ctx: Ctx, name: str, action: str) -> tuple[RegistryRepository, str]:
    """The repository and image of a data-plane name, when the grant may use that name for this
    action."""
    check_name(name)
    row, image = await store.resolve(ctx.session, name)
    need(ctx.grant, name, action)
    if row.cloud != ctx.grant.cloud:
        raise Fault("denied", "This key may not use that repository.", 403)
    return row, image


def json_body(doc: Any, status: int = 200, headers: dict[str, str] | None = None) -> Response:
    return Response(
        json.dumps(doc, separators=(",", ":")),
        status,
        {**DIST_VERSION, **(headers or {})},
        media_type="application/json",
    )


def empty(status: int, headers: dict[str, str] | None = None) -> Response:
    return Response(b"", status, {**DIST_VERSION, **(headers or {})})
