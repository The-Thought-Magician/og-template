"""The numbers, the frame and the one refusal type that the Borneo handlers share.

They sit in their own module so that the handler modules do not import the envelope, which imports
them. The op codes and error numbers are those of borneo 5.6.1 (serdeutil.py).
"""

from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.cloud.data.oracle_tables import Who

SERIAL_VERSION = 4
HEADER_VERSION = 4
CONTENT_TYPE = "application/octet-stream"

OP_DELETE, OP_DELETE_IF_VERSION = 0, 1
OP_GET = 2
OP_PUT, OP_PUT_IF_ABSENT, OP_PUT_IF_PRESENT, OP_PUT_IF_VERSION = 3, 4, 5, 6
OP_QUERY, OP_PREPARE, OP_WRITE_MULTIPLE, OP_MULTI_DELETE = 7, 8, 9, 10
OP_GET_TABLE, OP_GET_INDEXES, OP_GET_TABLE_USAGE, OP_LIST_TABLES = 11, 12, 13, 14
OP_TABLE_REQUEST, OP_SCAN, OP_INDEX_SCAN = 15, 16, 17
OP_SYSTEM_REQUEST, OP_SYSTEM_STATUS = 23, 24
OP_ADD_REPLICA, OP_DROP_REPLICA, OP_REPLICA_STATS = 33, 34, 35

UNKNOWN_OPERATION = 1
ILLEGAL_ARGUMENT = 4
BAD_PROTOCOL_MESSAGE = 17
OPERATION_NOT_SUPPORTED = 21
UNSUPPORTED_PROTOCOL = 24
UNSUPPORTED_QUERY_VERSION = 27
UNKNOWN_ERROR = 125

# The client's number for each cloud error name that the JSON API and the shared checks raise.
NUMBERS = {
    "IndexExists": 10,
    "IndexNotFound": 3,
    "InternalServerError": UNKNOWN_ERROR,
    "InvalidParameter": ILLEGAL_ARGUMENT,
    "LimitExceeded": 15,
    "MethodNotAllowed": OPERATION_NOT_SUPPORTED,
    "NotAuthorizedOrNotFound": 2,
    "NotFound": 14,
    "OperationNotSupported": OPERATION_NOT_SUPPORTED,
    "PreconditionFailed": 22,
    "RequestSizeLimitExceeded": 8,
    "TableExists": 9,
}


class BorneoError(Exception):
    """A refusal that has a client error number of its own and no cloud name."""

    def __init__(self, number: int, sentence: str) -> None:
        super().__init__(number, sentence)
        self.number = number
        self.sentence = sentence


def token_text(raw: bytes | bytearray) -> str:
    """A continuation key the client sent back: text that this machine wrote, or a refusal."""
    try:
        return bytes(raw).decode("utf-8")
    except UnicodeDecodeError:
        raise BorneoError(
            ILLEGAL_ARGUMENT, "The continuation key is not one this machine made."
        ) from None


@dataclass(frozen=True)
class Frame:
    """One decoded request: who asks, the op code, the table the header names (if any), the
    compartment the request header gives (if any), and the payload map."""

    who: Who
    op: int
    table: str | None
    compartment: str | None
    payload: dict[str, Any]

    @property
    def session(self) -> AsyncSession:
        return self.who.call.session

    @property
    def now(self) -> datetime:
        return self.who.call.now

    def table_name(self) -> str:
        """The header's table name, lower-cased as the JSON API lower-cases it. A call that needs a
        table and names none is refused in a sentence."""
        if not self.table:
            raise BorneoError(ILLEGAL_ARGUMENT, "The request names no table.")
        return self.table.lower()

    def need_compartment(self) -> str:
        if not self.compartment:
            raise BorneoError(
                ILLEGAL_ARGUMENT,
                "The request names no compartment; send the compartment id in its header.",
            )
        return self.compartment
