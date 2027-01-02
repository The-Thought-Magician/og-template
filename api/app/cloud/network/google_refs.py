"""Which compute resources point at which. A resource that another one still uses cannot be
deleted, and the refusal names the one that uses it. A reference is a full or relative URL inside
a document, so every URL in a document is read as (collection, name) and compared; this is the same
for a map, a proxy, a certificate and a network endpoint group."""

from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.cloud.network import google_values as values
from app.cloud.network.tables_google import NetworkGoogleResource

SERVICE = "compute"


def _pairs(value: Any, out: set[tuple[str, str]]) -> set[tuple[str, str]]:
    """Every (collection, name) that a URL inside the value names."""
    if isinstance(value, str) and "/" in value:
        parts = value.rstrip("/").split("/")
        if len(parts) >= 2 and parts[-2] and parts[-1] and "projects" in parts:
            out.add((parts[-2], parts[-1]))
    elif isinstance(value, dict):
        for item in value.values():
            _pairs(item, out)
    elif isinstance(value, list):
        for item in value:
            _pairs(item, out)
    return out


async def check_unused(
    session: AsyncSession, project: str, collection: str, name: str, kind: str
) -> None:
    """Refuses when a compute document of this project, or a certificate map, names it."""
    query = select(NetworkGoogleResource).where(
        NetworkGoogleResource.service == SERVICE,
        NetworkGoogleResource.project == project,
        NetworkGoogleResource.collection != "operations",
    )  # fmt: skip
    for row in (await session.execute(query)).scalars():
        if row.collection == collection and row.name == name:
            continue
        if (collection, name) in _pairs(row.body, set()):
            raise values.precondition(
                f"The {kind} {name} is still used by {row.collection} {row.name}; "
                "remove that first."
            )
