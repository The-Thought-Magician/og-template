"""The socket client on its own: the transport it makes when none is given, and the plain sentences
for a copy read that times out or finds no socket."""

from pathlib import Path

import httpx
import pytest

from app.cloud.containers import ContainerError, ContainerTimeout
from app.cloud.containers.client import NO_SERVICE, TIMED_OUT, DockerClient


async def test_a_client_made_without_a_transport_uses_the_socket_and_closes(
    tmp_path: Path,
) -> None:
    client = DockerClient(str(tmp_path / "missing.sock"))
    await client.aclose()


async def test_a_copy_read_that_times_out_or_finds_no_socket_is_a_plain_sentence() -> None:
    def slow(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("slow", request=request)

    def dead(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("no socket", request=request)

    client = DockerClient("/unused.sock", transport=httpx.MockTransport(slow))
    with pytest.raises(ContainerTimeout) as timed:
        await client.get_capped("read", "/archive", cap=10, too_big="too big")
    assert timed.value.message == TIMED_OUT
    await client.aclose()

    client = DockerClient("/unused.sock", transport=httpx.MockTransport(dead))
    with pytest.raises(ContainerError) as gone:
        await client.get_capped("read", "/archive", cap=10, too_big="too big")
    assert gone.value.message == NO_SERVICE
    await client.aclose()
