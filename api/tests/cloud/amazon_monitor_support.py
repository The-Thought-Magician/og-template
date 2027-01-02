"""Helpers for the Amazon monitor tests through the HTTP door. The shared test keys have no monitor
prefix, so a monitor test makes its own: one key that may use every name, and one that may use
only names that start with app-. No cloud is called."""

import json
from typing import Any

import httpx
from fastapi import FastAPI

from app.cloud.auth import add_key

from .conftest import SECRET, Aws

LOGS = {"content-type": "application/x-amz-json-1.1"}
MONITORING = {"content-type": "application/x-amz-json-1.0"}


async def add_monitor_keys(cloud: FastAPI) -> None:
    async with cloud.state.sessions.begin() as session:
        await add_key(session, SECRET, "", "", "mon-all", "mon-all-secret", monitor_prefix="")
        await add_key(session, SECRET, "", "", "mon-app", "mon-app-secret", monitor_prefix="app-")


def full_key(aws: Aws) -> Aws:
    return Aws(aws.http, "mon-all", "mon-all-secret")


def limited_key(aws: Aws) -> Aws:
    return Aws(aws.http, "mon-app", "mon-app-secret")


async def logs(client: Aws, op: str, **params: Any) -> httpx.Response:
    body = json.dumps(params).encode()
    return await client.send(
        "POST", "/", body, LOGS | {"x-amz-target": f"Logs_20140328.{op}"}, "logs"
    )


async def monitoring(client: Aws, op: str, **params: Any) -> httpx.Response:
    body = json.dumps(params).encode()
    target = {"x-amz-target": f"GraniteServiceVersion20100801.{op}"}
    return await client.send("POST", "/", body, MONITORING | target, "monitoring")


def code_of(response: httpx.Response) -> str:
    return response.json()["__type"]
