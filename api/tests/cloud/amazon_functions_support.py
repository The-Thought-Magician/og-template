"""Helpers for the Lambda HTTP tests: a function body that uploads, and the signed call to the
`lambda` service, with the same zip as the other Lambda tests."""

import base64
import io
import json
import zipfile
from typing import Any

from .conftest import Aws

JSON = {"content-type": "application/json"}


def code_zip() -> str:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as archive:
        archive.writestr("app.py", "def handler(event, context):\n    return event\n")
    return base64.b64encode(buf.getvalue()).decode("ascii")


def create_body(name: str) -> bytes:
    body: dict[str, Any] = {
        "FunctionName": name,
        "Runtime": "python3.13",
        "Handler": "app.handler",
        "Role": "arn:aws:iam::000000000000:role/run",
        "Code": {"ZipFile": code_zip()},
    }
    return json.dumps(body).encode()


async def lambda_call(client: Aws, method: str, path: str, body: bytes = b"") -> Any:
    return await client.send(method, path, body, JSON, "lambda")
