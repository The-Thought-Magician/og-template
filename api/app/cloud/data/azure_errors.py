"""The refusals of the Azure data services, each in the shape its own client reads.

Table Storage answers in OData JSON, or in XML for the ACL and service calls. Cosmos answers
with a small JSON body and its activity id. The shape rides on the refusal, so the server's
generic `render` can answer for the right service.
"""

import json
from xml.sax.saxutils import escape

from starlette.responses import Response

from app.cloud.call import Refused

JSON_TABLE = "table"
XML_TABLE = "table-xml"
COSMOS = "cosmos"
TABLE_VERSION = "2019-02-02"


class Failure(Refused):
    """A refusal that knows the shape of its service's answer."""

    def __init__(self, code: str, message: str, status: int = 400, shape: str = JSON_TABLE) -> None:
        super().__init__(code, message, status)
        self.shape = shape


def table(code: str, message: str, status: int = 400) -> Failure:
    return Failure(code, message, status, JSON_TABLE)


def table_xml(code: str, message: str, status: int = 400) -> Failure:
    return Failure(code, message, status, XML_TABLE)


def cosmos(code: str, message: str, status: int = 400) -> Failure:
    return Failure(code, message, status, COSMOS)


INTERNAL = table("InternalError", "The server failed. Try again.", 500)
STORE = table("InvalidInput", "A value holds a character that cannot be stored.")


def render(refused: Refused, request_id: str) -> Response:
    """The error body and headers of the refusal's service."""
    shape = getattr(refused, "shape", JSON_TABLE)
    if shape == COSMOS:
        body = json.dumps({"code": refused.code, "message": refused.message})
        headers = {"x-ms-activity-id": request_id}
        return _reply(body, refused.status, headers, "application/json")
    if shape == XML_TABLE:
        body = (
            '<?xml version="1.0" encoding="utf-8"?>'
            f"<Error><Code>{escape(refused.code)}</Code>"
            f"<Message>{escape(refused.message)}</Message></Error>"
        )
        headers = {"x-ms-request-id": request_id, "x-ms-version": TABLE_VERSION}
        return _reply(body, refused.status, headers, "application/xml")
    body = json.dumps(
        {
            "odata.error": {
                "code": refused.code,
                "message": {"lang": "en-US", "value": refused.message},
            }
        }
    )
    headers = {
        "x-ms-request-id": request_id,
        "x-ms-version": TABLE_VERSION,
        "x-ms-error-code": refused.code,
    }
    return _reply(body, refused.status, headers, "application/json;odata=minimalmetadata")


def _reply(body: str, status: int, headers: dict[str, str], media: str) -> Response:
    if status == 304:
        # A 304 has no body, and the ETag of the unchanged item is already with the client.
        return Response(status_code=304, headers=headers)
    return Response(body, status, headers=headers, media_type=media)
