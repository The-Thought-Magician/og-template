"""Helpers for the Azure Pipelines tests that call the build API through the server's door: a key
made by the key factory and signed in with Basic, as the Azure DevOps client does, a recorder in
place of the runner, and rows written straight to the database. No container starts."""

from __future__ import annotations

import base64
import json
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

import httpx
from fastapi import FastAPI

from app.cloud.compute.tables_azure_pipelines import (
    AzurePipelineBuild,
    AzurePipelineDefinition,
    AzurePipelineLog,
)
from app.cloud.keys import make_azure
from app.config import Settings

ORG = "org1"
PROJECT = "proj1"
BUILD_API = f"/{ORG}/{PROJECT}/_apis/build"
NOW = datetime(2027, 1, 1, 12, 0, 0, tzinfo=UTC)
STEP = {"task": {"id": "6c731c3c-3c68-459a-a5c9-bde6e6595b5b"}, "inputs": {"script": "echo hi"}}


@dataclass
class Recorder:
    """Takes the place of the runner: a queued build is recorded and never run."""

    started: list[int] = field(default_factory=list)

    def start(self, build_id: int) -> None:
        self.started.append(build_id)


@dataclass
class Door:
    cloud: FastAPI
    settings: Settings
    http: httpx.AsyncClient
    recorder: Recorder

    async def key(self, functions: str | None) -> dict[str, str]:
        """A new Azure key whose function prefix is `functions` (None: no names, "": every name).
        Returns its Basic sign-in header: the key's ID and its secret."""
        async with self.cloud.state.sessions.begin() as session:
            lines = await make_azure(session, self.settings, None, functions=functions)
        values = dict(line.split("=", 1) for line in lines.splitlines())
        pair = f"{values['AZURE_CLIENT_ID']}:{values['AZURE_CLIENT_SECRET']}"
        return {"authorization": "Basic " + base64.b64encode(pair.encode()).decode()}

    async def send(
        self,
        method: str,
        path: str,
        auth: dict[str, str],
        *,
        body: object = None,
        raw: bytes | None = None,
    ) -> httpx.Response:
        content = raw if raw is not None else _json_bytes(body)
        return await self.http.request(method, path, headers=auth, content=content)


def _json_bytes(body: object) -> bytes | None:
    return None if body is None else json.dumps(body).encode()


async def seed_definition(
    cloud: FastAPI,
    name: str,
    *,
    organization: str = ORG,
    project: str = PROJECT,
    body: dict[str, Any] | None = None,
) -> int:
    """A definition row, as the definitions call keeps one, with one step."""
    kept = body if body is not None else {"name": name, "process": {"phases": [{"steps": [STEP]}]}}
    async with cloud.state.sessions.begin() as session:
        row = AzurePipelineDefinition(
            organization=organization,
            project=project,
            name=name,
            revision=1,
            body=kept,
            build_count=0,
            created_at=NOW,
            updated_at=NOW,
        )
        session.add(row)
        await session.flush()
        return row.id


async def seed_build(
    cloud: FastAPI,
    definition_id: int,
    *,
    status: str = "completed",
    result: str | None = "succeeded",
    number: str = "1",
    organization: str = ORG,
    project: str = PROJECT,
    body: dict[str, Any] | None = None,
    timeline: list[dict[str, Any]] | None = None,
    started: bool = True,
    finished: bool = True,
) -> int:
    async with cloud.state.sessions.begin() as session:
        row = AzurePipelineBuild(
            organization=organization,
            project=project,
            definition_id=definition_id,
            number=number,
            status=status,
            result=result,
            body=body if body is not None else {"reason": "manual", "sourceBranch": "main"},
            timeline=timeline or [],
            key_id="KEY",
            queued_at=NOW,
            started_at=NOW if started else None,
            finished_at=NOW if finished else None,
        )
        session.add(row)
        await session.flush()
        return row.id


async def seed_log(cloud: FastAPI, build_id: int, log_id: int, content: str) -> None:
    async with cloud.state.sessions.begin() as session:
        session.add(
            AzurePipelineLog(
                build_id=build_id,
                log_id=log_id,
                content=content,
                line_count=len(content.splitlines()),
                created_at=NOW,
            )
        )
