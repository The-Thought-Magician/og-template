"""The address of a Vertex AI call: the version, project, location, publisher, model and method.

The address is read as it was sent, and each name is checked after it is unquoted, so that an
encoded slash cannot move a name into another place.
"""

import re
from dataclasses import dataclass
from urllib.parse import parse_qs, unquote

from app.cloud.call import Refused, Request

PREFIX = re.compile(r"/v1(beta1)?/projects/[^/]+/locations/[^/]+/publishers/")
ROUTE = re.compile(
    r"/(?P<version>v1beta1|v1)/projects/(?P<project>[^/]+)/locations/(?P<location>[^/]+)"
    r"/publishers/(?P<publisher>[^/]+)/models/(?P<model>[^/:]+)(?::(?P<method>[A-Za-z]+))?"
)
NAME = re.compile(r"[A-Za-z0-9._-]{1,128}")
NAMES = ("project", "location", "publisher", "model")


@dataclass(frozen=True)
class Route:
    version: str
    project: str
    location: str
    publisher: str
    model: str
    # The word after the colon, such as generateContent. Empty for an address of a resource.
    method: str
    # The `alt` query value, or None when it was not sent.
    alt: str | None


def matches(raw_path: str) -> bool:
    """Whether the address belongs to the Vertex AI calls, so that the secrets calls, which share
    the /v1/projects/ start, do not take it."""
    return PREFIX.match(raw_path) is not None


def not_known() -> Refused:
    return Refused("NOT_FOUND", "This Vertex AI call is not known.", 404)


def read(request: Request) -> Route:
    match = ROUTE.fullmatch(request.raw_path)
    if match is None:
        raise not_known()
    values = {key: unquote(match.group(key)) for key in (*NAMES, "version")}
    for key in NAMES:
        if NAME.fullmatch(values[key]) is None:
            raise Refused("INVALID_ARGUMENT", f"The {key} name is not valid.", 400)
    alt = parse_qs(request.query).get("alt", [None])[0]
    return Route(
        version=values["version"],
        project=values["project"],
        location=values["location"],
        publisher=values["publisher"],
        model=values["model"],
        method=match.group("method") or "",
        alt=alt,
    )
