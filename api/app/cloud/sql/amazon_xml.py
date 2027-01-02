"""The XML of RDS and ElastiCache answers. A result is a dict; a dict is nested elements, a `Many`
is a list wrapped in its own element, and a datetime is written the way the cloud writes it."""

from dataclasses import dataclass
from datetime import datetime
from typing import Any
from xml.sax.saxutils import escape

from starlette.responses import Response

from app.cloud.call import Refused

RDS_NAMESPACE = "http://rds.amazonaws.com/doc/2014-10-31/"
ELASTICACHE_NAMESPACE = "http://elasticache.amazonaws.com/doc/2015-02-02/"
XML_TYPE = "text/xml"


@dataclass(frozen=True)
class Many:
    """A list: `<wrapper><member>...</member><member>...</member></wrapper>`."""

    wrapper: str
    member: str
    items: list[dict[str, Any]]


def when(value: datetime | None) -> str | None:
    if value is None:
        return None
    return value.strftime("%Y-%m-%dT%H:%M:%S.000Z")


def _value(name: str, value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, Many):
        inner = "".join(_member(value.member, item) for item in value.items)
        return f"<{name}>{inner}</{name}>"
    if isinstance(value, dict):
        return f"<{name}>{_fields(value)}</{name}>"
    if isinstance(value, bool):
        return f"<{name}>{'true' if value else 'false'}</{name}>"
    if isinstance(value, datetime):
        return f"<{name}>{when(value)}</{name}>"
    return f"<{name}>{escape(str(value))}</{name}>"


def _member(name: str, item: dict[str, Any]) -> str:
    return f"<{name}>{_fields(item)}</{name}>"


def _fields(values: dict[str, Any]) -> str:
    return "".join(_value(key, value) for key, value in values.items())


def result_xml(namespace: str, action: str, result: dict[str, Any] | None, request_id: str) -> str:
    """The answer of a successful call. An operation with no result sends only its metadata."""
    body = ""
    if result is not None:
        body = f"<{action}Result>{_fields(result)}</{action}Result>"
    metadata = f"<ResponseMetadata><RequestId>{escape(request_id)}</RequestId></ResponseMetadata>"
    return (
        f'<?xml version="1.0" encoding="UTF-8"?><{action}Response xmlns="{namespace}">'
        f"{body}{metadata}</{action}Response>"
    )


def error_xml(namespace: str, refused: Refused, request_id: str) -> str:
    fault = "Receiver" if refused.status >= 500 else "Sender"
    return (
        f'<ErrorResponse xmlns="{namespace}">'
        f"<Error><Type>{fault}</Type><Code>{escape(refused.code)}</Code>"
        f"<Message>{escape(refused.message)}</Message></Error>"
        f"<RequestId>{escape(request_id)}</RequestId></ErrorResponse>"
    )


def xml_response(body: str, status: int = 200) -> Response:
    return Response(body, status, media_type=XML_TYPE)
