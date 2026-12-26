"""The bulk API that Elasticsearch and OpenSearch share: one action line before each document."""

import json
from collections.abc import Mapping, Sequence

import httpx

from app.platforms import PlatformError, call, read_answer
from app.platforms.logs import Line


async def send(
    platform: str,
    http: httpx.AsyncClient,
    url: str,
    action: str,
    lines: Sequence[Line],
    headers: Mapping[str, str],
) -> None:
    body = "".join(
        json.dumps({action: {}})
        + "\n"
        + json.dumps({"@timestamp": line.time.isoformat(), **line.document})
        + "\n"
        for line in lines
    )
    request = http.build_request(
        "POST",
        url,
        content=body,
        headers={**headers, "Content-Type": "application/x-ndjson"},
    )
    response = await call(platform, http, request)
    # A refused document comes with status 200.
    if read_answer(platform, response, "errors") is not False:
        raise PlatformError(platform, response.status_code, "lines_refused")
