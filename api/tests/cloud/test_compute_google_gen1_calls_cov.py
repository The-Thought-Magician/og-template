"""A 1st gen `:call` that waits for its run, when the run does not end in time, and the answer of a
run whose row cannot be read. The box is a fake that never ends, so the wait is the one that ends;
the runner is the real one. The answers of a run that ends are in the 1st gen HTTP tests."""

from __future__ import annotations

import asyncio
import json
from typing import Any, cast

import httpx
import pytest

from app.cloud.compute import google_gen1_calls as calls
from app.cloud.compute import google_gen1_handoff as handoff
from app.cloud.compute.google_gen1_runner import Gen1Runner
from app.cloud.compute.settings_google_functions import GoogleFunctionsSettings
from app.cloud.containers import ContainerDriver
from app.cloud.containers.driver import JobResult

from .containers_support import settings as container_settings
from .test_compute_google_gen1_http import (  # noqa: F401
    FakeDriver,
    Held,
    box,
    deployed,
    http,
    on,
    region,
    signed_in,
)
from .test_topics_google import app  # noqa: F401


class Endless(FakeDriver):
    """A box whose job never ends, until it is cancelled."""

    async def run_job(self, spec: Any, timeout_s: int = 300) -> JobResult:
        await asyncio.Event().wait()
        return self.result


async def test_a_call_whose_box_runs_past_its_wait_answers_that_the_run_did_not_end(
    http: httpx.AsyncClient,
    region: str,
    on: None,
    signed_in: None,
    box: Held,
    app: Any,
    tmp_path: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await deployed(http, region, box)
    monkeypatch.setenv("GOOGLE_FUNCTIONS_CALL_SECONDS", "1")
    driver = Endless(container_settings(container_files_dir=str(tmp_path)), JobResult(0, "", False))
    gen = Gen1Runner(
        app.state.sessions,
        cast(ContainerDriver, driver),
        GoogleFunctionsSettings(google_functions_runtimes={"python312": "python:3.12-slim"}),
    )
    handoff.set_runner(gen)
    try:
        answer = await http.post(
            f"/v1/projects/p1/locations/{region}/functions/fn-one:call", json={"data": "hi"}
        )
    finally:
        await gen.aclose()
    assert answer.status_code == 200, answer.text
    assert answer.json()["error"] == calls.NOT_IN_TIME


async def test_a_call_whose_run_row_cannot_be_read_answers_with_the_fault_sentence(
    app: Any,
) -> None:
    answer = await calls.finish(
        calls.Pending(run_id="no-such-run", seconds=0.0, webhook=False),
        app.state.sessions,
        "request-one",
    )
    body = json.loads(bytes(answer.body))
    assert body["error"] == calls.FAULT
    assert body["executionId"] == "no-such-run"
