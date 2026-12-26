import asyncio
import os
import runpy
import signal
import socket
import sys

import httpx
import pytest
from fastapi import FastAPI

from app.cloud import commands

from .conftest import SECRET, Aws, arn


@pytest.fixture
def environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATABASE_URL", os.environ["TEST_DATABASE_URL"])
    monkeypatch.setenv("CLOUD_SECRET", SECRET)


async def test_the_owner_manages_keys(
    cloud: FastAPI, environment: None, aws: Aws, capsys: pytest.CaptureFixture[str]
) -> None:
    assert await commands.main(["key", "add", "--queues", "app-"]) == 0
    printed = capsys.readouterr().out.split()
    key_id, secret = (line.partition("=")[2] for line in printed)
    made = Aws(aws.http, key_id, secret)
    assert await made.queue("app-made")
    assert await commands.main(["key", "add", "--id", "test-id", "--secret", "test-own"]) == 0
    assert "test-own" not in capsys.readouterr().out
    assert await commands.main(["key", "list"]) == 0
    assert "test-id  queues=None  groups=None" in capsys.readouterr().out
    assert await commands.main(["key", "remove", "test-id"]) == 0
    assert await commands.main(["key", "list"]) == 0
    assert "test-id" not in capsys.readouterr().out


async def test_the_owner_makes_a_queue_with_its_dead_letters(
    cloud: FastAPI, environment: None, aws: Aws, capsys: pytest.CaptureFixture[str]
) -> None:
    assert await commands.main(["create", "jobs", "--dead-letters", "dead"]) == 0
    url = capsys.readouterr().out.strip()
    attributes = await aws.sqs("GetQueueAttributes", QueueUrl=url, AttributeNames=["All"])
    assert arn("dead") in attributes["Attributes"]["RedrivePolicy"]
    assert '"maxReceiveCount": 5' in attributes["Attributes"]["RedrivePolicy"]
    assert await commands.main(["create", "plain"]) == 0


async def test_a_key_needs_the_server_secret(
    cloud: FastAPI, environment: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("CLOUD_SECRET")
    with pytest.raises(SystemExit, match="CLOUD_SECRET"):
        await commands.main(["key", "add"])


async def test_the_owner_looks_at_dead_letters_and_sends_them_back(
    cloud: FastAPI, environment: None, aws: Aws, capsys: pytest.CaptureFixture[str]
) -> None:
    await aws.queue("dead")
    policy = f'{{"deadLetterTargetArn": "{arn("dead")}", "maxReceiveCount": 1}}'
    url = await aws.queue("jobs", RedrivePolicy=policy)
    await aws.sqs("SendMessage", QueueUrl=url, MessageBody="poison")
    await aws.receive(url, VisibilityTimeout=0)
    assert await aws.receive(url) == []

    assert await commands.main(["queues"]) == 0
    assert "dead  waiting=1  in_flight=0  delayed=0" in capsys.readouterr().out
    assert await commands.main(["peek", "dead"]) == 0
    shown = capsys.readouterr().out
    assert "'poison'" in shown and "from=jobs" in shown
    assert await commands.main(["redrive", "dead"]) == 0
    assert await aws.bodies(url, WaitTimeSeconds=5) == ["poison"]
    assert await commands.main(["redrive", "dead", "--to", "jobs"]) == 0
    capsys.readouterr()
    for wrong in (["peek", "absent"], ["redrive", "jobs"]):
        assert await commands.main(wrong) == 1


async def test_serve_until_stopped(
    cloud: FastAPI, environment: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    with socket.socket() as free:
        free.bind(("127.0.0.1", 0))
        port = free.getsockname()[1]
    monkeypatch.setenv("CLOUD_PORT", str(port))
    # uvicorn raises the signal again once it has stopped, which must not end the tests.
    before = signal.signal(signal.SIGTERM, lambda *_: None)
    try:
        running = asyncio.create_task(commands.main([]))
        # Connecting is retried while the server starts.
        transport = httpx.AsyncHTTPTransport(retries=8)
        async with httpx.AsyncClient(transport=transport, timeout=10) as http:
            response = await http.get(f"http://127.0.0.1:{port}/")
        assert response.status_code == 403
        os.kill(os.getpid(), signal.SIGTERM)
        assert await asyncio.wait_for(running, 10) == 0
    finally:
        signal.signal(signal.SIGTERM, before)


def test_the_module_runs_the_command_line(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake(argv: list[str]) -> int:
        return len(argv)

    monkeypatch.delitem(sys.modules, "app.cloud.__main__", raising=False)
    monkeypatch.setattr(commands, "main", fake)
    monkeypatch.setattr(sys, "argv", ["app.cloud", "queues"])
    with pytest.raises(SystemExit) as ended:
        runpy.run_module("app.cloud.__main__", run_name="__main__")
    assert ended.value.code == 1
