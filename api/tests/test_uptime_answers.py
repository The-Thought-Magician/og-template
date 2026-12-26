"""What our own checker counts as an answer."""

import httpx
import pytest

from app.uptime_check import answers


@pytest.mark.parametrize(("status", "up"), [(200, True), (302, True), (404, False), (500, False)])
async def test_an_error_status_is_down(status: int, up: bool) -> None:
    transport = httpx.MockTransport(lambda _: httpx.Response(status))
    async with httpx.AsyncClient(transport=transport) as http:
        assert await answers(http, "https://a.example") is up


async def test_no_answer_is_down() -> None:
    def refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused")

    async with httpx.AsyncClient(transport=httpx.MockTransport(refuse)) as http:
        assert await answers(http, "https://a.example") is False
