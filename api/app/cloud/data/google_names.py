"""Names of Google's Firestore and Bigtable resources, as the clients send them, and their checks.

A name is never put into SQL text: it is only compared and passed as a parameter.
"""

import re
import secrets
from dataclasses import dataclass
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.cloud.call import Refused


@dataclass(frozen=True)
class Scope:
    """What one Google key may use: its id, and the name prefixes of its Firestore databases and
    its Bigtable instances and tables. None means every name, as the key's settings say."""

    key_id: str
    firestore_prefix: str | None
    bigtable_prefix: str | None


def scope_of(key_id: str, settings: dict[str, Any] | None) -> Scope:
    """The key's scope, from the prefixes its settings hold under `firestore` and `bigtable`."""
    values = settings or {}
    return Scope(
        key_id, _text_or_none(values.get("firestore")), _text_or_none(values.get("bigtable"))
    )


def _text_or_none(value: Any) -> str | None:
    return value if isinstance(value, str) else None


# Longest document path kept, so that the unique index on it fits a Postgres index entry.
# This is this server's own limit, not a Google one (see the docs, "Not confirmed").
MAX_PATH_BYTES = 2000
AUTO_ID_CHARS = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789"
# The gRPC status number of each Google error name, for the statuses of a batch.
GRPC_CODE = {
    "INVALID_ARGUMENT": 3,
    "NOT_FOUND": 5,
    "ALREADY_EXISTS": 6,
    "PERMISSION_DENIED": 7,
    "RESOURCE_EXHAUSTED": 8,
    "FAILED_PRECONDITION": 9,
    "ABORTED": 10,
    "OUT_OF_RANGE": 11,
    "UNIMPLEMENTED": 12,
    "INTERNAL": 13,
    "UNAVAILABLE": 14,
    "UNAUTHENTICATED": 16,
}
DATABASE = re.compile(r"projects/([^/]+)/databases/([^/]+)")
INSTANCE = re.compile(r"projects/([^/]+)/instances/([^/]+)")
TABLE = re.compile(r"projects/([^/]+)/instances/([^/]+)/tables/([^/]+)")
# Bigtable id rules (not confirmed here; the client rejects nothing, the server does).
BIGTABLE_ID = re.compile(r"[a-z][a-z0-9-]{5,29}")
TABLE_ID = re.compile(r"[_a-zA-Z0-9][-_.a-zA-Z0-9]{0,49}")


def mask_paths(mask: Any) -> list[str]:
    """The paths of a field mask. REST sends it as comma-joined text in the query; the JSON form
    is a dict with `paths` or `fieldPaths`; a list is taken as it is."""
    if mask is None or mask == "":
        return []
    if isinstance(mask, str):
        return [path for path in mask.split(",") if path]
    if isinstance(mask, dict):
        return [str(path) for path in (mask.get("paths") or mask.get("fieldPaths") or [])]
    if isinstance(mask, list):
        return [str(path) for path in mask]
    raise bad("An update mask is a list of field paths.")


def bad(message: str) -> Refused:
    return Refused("INVALID_ARGUMENT", message, 400)


# The most items one list call answers. A longer list is refused, never cut short.
MAX_LIST = 1_000


async def listed(session: AsyncSession, stmt: Any, what: str) -> list[Any]:
    """The rows of a list call, at most MAX_LIST; one more is a refusal."""
    rows = list((await session.execute(stmt.limit(MAX_LIST + 1))).scalars())
    if len(rows) > MAX_LIST:
        raise Refused(
            "RESOURCE_EXHAUSTED", f"There are more than {MAX_LIST} {what}; narrow the list.", 429
        )
    return rows


async def lock_row_of(session: AsyncSession, model: Any, row_id: int) -> None:
    """Locks one row until the transaction ends, and reloads it, so a read-then-write cannot lose an
    update made by a parallel call."""
    await session.execute(
        select(model)
        .where(model.id == row_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )


def missing(message: str) -> Refused:
    return Refused("NOT_FOUND", message, 404)


def denied(message: str = "This key may not use that name.") -> Refused:
    return Refused("PERMISSION_DENIED", message, 403)


def allowed(prefix: str | None, name: str) -> None:
    """A key with a prefix may use only the names that start with it."""
    if prefix is not None and not name.startswith(prefix):
        raise denied()


def database_of(name: str) -> str:
    """`projects/p/databases/d` from a database or document name."""
    found = DATABASE.match(name)
    if found is None:
        raise bad("A database name is projects/PROJECT/databases/DATABASE.")
    return found.group(0)


def database_id(database: str) -> str:
    return database.rsplit("/", 1)[-1]


def document_parts(name: str) -> tuple[str, list[str]]:
    """The database of a document or collection path, and the segments after `documents`."""
    if len(name.encode()) > MAX_PATH_BYTES:
        raise bad("A document path may be at most 2,000 bytes on this server.")
    database = database_of(name)
    rest = name[len(database) :]
    if not rest.startswith("/documents/"):
        raise bad("A document path goes through .../documents/COLLECTION/DOCUMENT.")
    segments = rest[len("/documents/") :].split("/")
    if any(not segment for segment in segments):
        raise bad("A document path has an empty segment.")
    return database, segments


def check_document_name(name: str) -> tuple[str, list[str]]:
    """A document path: an even number of segments, collection then document, and so on."""
    database, segments = document_parts(name)
    if len(segments) % 2 != 0:
        raise bad("A document path names a document, not a collection.")
    return database, segments


def check_collection_name(name: str) -> tuple[str, list[str]]:
    """A collection path: an odd number of segments."""
    database, segments = document_parts(name)
    if len(segments) % 2 != 1:
        raise bad("A collection path names a collection, not a document.")
    return database, segments


def check_doc_id(doc_id: str) -> str:
    """A document ID: one segment, at most 1,500 bytes, not `.` or `..`."""
    if not doc_id or "/" in doc_id or doc_id in (".", "..") or len(doc_id.encode()) > 1500:
        raise bad("A document ID is one name of up to 1,500 bytes, without a slash.")
    if doc_id.startswith("__") and doc_id.endswith("__"):
        raise bad("A document ID may not start and end with two underscores.")
    return doc_id


def auto_id() -> str:
    """A random 20 character ID, for a document created without one."""
    return "".join(secrets.choice(AUTO_ID_CHARS) for _ in range(20))


def instance_parts(name: str) -> tuple[str, str]:
    found = INSTANCE.fullmatch(name)
    if found is None:
        raise bad("An instance name is projects/PROJECT/instances/INSTANCE.")
    return found.group(1), found.group(2)


def table_parts(name: str) -> tuple[str, str, str]:
    found = TABLE.fullmatch(name)
    if found is None:
        raise bad("A table name is projects/PROJECT/instances/INSTANCE/tables/TABLE.")
    return found.group(1), found.group(2), found.group(3)


def check_instance_id(value: str) -> str:
    if BIGTABLE_ID.fullmatch(value) is None:
        raise bad("An instance or cluster ID is 6 to 30 lower case letters, digits or hyphens.")
    return value


def check_table_id(value: str) -> str:
    if TABLE_ID.fullmatch(value) is None:
        raise bad(
            "A table or app profile ID is 1 to 50 letters, digits, dots, dashes or underscores."
        )
    return value
