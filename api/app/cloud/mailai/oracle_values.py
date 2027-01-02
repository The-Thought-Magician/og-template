"""What the Oracle calls of this part share: the error and answer shapes, the time format, and the
error name for a value that is not valid.
"""

import json
from datetime import UTC, datetime

from starlette.responses import Response

from app.cloud.call import Refused

INVALID = "InvalidParameter"
JSON_TYPE = "application/json"


def error(refused: Refused, request_id: str) -> Response:
    """Oracle's error object: the code and the message, with the request id in a header."""
    body = {"code": refused.code, "message": refused.message}
    return Response(
        json.dumps(body),
        refused.status,
        headers={"opc-request-id": request_id},
        media_type=JSON_TYPE,
    )


def answer(body: dict[str, object], request_id: str) -> Response:
    """A call that worked: 200 with the JSON body and the request id."""
    return Response(
        json.dumps(body),
        200,
        headers={"opc-request-id": request_id},
        media_type=JSON_TYPE,
    )


def stamp(when: datetime) -> str:
    """UTC with milliseconds and a Z, as Oracle writes its times."""
    utc = when.astimezone(UTC)
    return utc.strftime("%Y-%m-%dT%H:%M:%S.") + f"{utc.microsecond // 1000:03d}Z"
