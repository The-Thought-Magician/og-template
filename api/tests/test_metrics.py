"""Metrics are queued, added up and sent from a thread, and never slow or break a request."""

from collections.abc import Sequence

import httpx
import pytest
from fastapi import FastAPI

from app import metrics
from app.config import Settings
from app.platforms import PlatformError
from app.platforms.metrics import Point, exposition


class Kept:
    def __init__(self, error: Exception | None = None) -> None:
        self.batches: list[list[Point]] = []
        self.error = error

    async def send(self, points: Sequence[Point]) -> None:
        self.batches.append(list(points))
        if self.error:
            raise self.error


def by_name(points: list[Point]) -> dict[str, Point]:
    return {point.name: point for point in points}


def test_counts_gauges_and_timings_are_added_up() -> None:
    kept = Kept()
    measured = metrics.Metrics(kept, every=60)
    measured.count("jobs_total", job="a")
    measured.count("jobs_total", job="a")
    measured.gauge("level", 1)
    measured.gauge("level", 4)
    measured.timing("wait_seconds", 3.0)
    measured.timing("wait_seconds", 1.0)
    measured.close()
    found = by_name(kept.batches[-1])
    assert (found["jobs_total"].value, found["jobs_total"].change) == (2, 2)
    assert found["jobs_total"].labels["job"] == "a"
    assert "instance" in found["jobs_total"].labels
    assert found["level"].value == 4
    assert found["wait_seconds_count"].value == 2
    assert found["wait_seconds_sum"].value == 4.0
    assert found["wait_seconds_max"].value == 3.0
    assert found["wait_seconds_max"].kind == "gauge"


def test_the_next_batch_has_every_series_with_only_what_is_new_as_change() -> None:
    measured = metrics.Metrics(Kept(), every=60)
    measured.close()
    measured.count("seen_total", 5)
    measured.timing("wait_seconds", 2.0)
    measured._take()  # pyright: ignore[reportPrivateUsage]
    again = by_name(measured._take())  # pyright: ignore[reportPrivateUsage]
    assert (again["seen_total"].value, again["seen_total"].change) == (5, 0)
    assert again["wait_seconds_max"].value == 0


def test_a_full_queue_drops_and_counts() -> None:
    measured = metrics.Metrics(Kept(), size=1, every=60)
    measured.close()
    measured.count("a_total")
    measured.count("a_total")
    found = by_name(measured._take())  # pyright: ignore[reportPrivateUsage]
    assert found["a_total"].value == 1
    assert found["metrics_dropped_total"].value == 1


def test_the_number_of_series_is_bounded() -> None:
    measured = metrics.Metrics(Kept(), most=1, every=60)
    measured.close()
    measured.count("a_total")
    measured.count("b_total")
    measured.timing("c_seconds", 1)
    assert list(by_name(measured._take())) == ["a_total"]  # pyright: ignore[reportPrivateUsage]


def test_a_batch_that_fails_is_logged_without_its_text(caplog: pytest.LogCaptureFixture) -> None:
    measured = metrics.Metrics(Kept(PlatformError("Some meter", 500)), every=60)
    measured.count("a_total")
    measured.close()
    assert "1 metrics not sent: Some meter 500 None" in caplog.text


async def test_nothing_measured_sends_nothing_and_the_client_is_closed() -> None:
    kept = Kept()
    http = httpx.AsyncClient()
    metrics.Metrics(kept, http, every=0.01).close()
    assert kept.batches == []
    assert http.is_closed


async def test_requests_are_labelled_by_route_template_never_by_path() -> None:
    app = FastAPI()

    @app.get("/api/files/{name}")
    async def read(name: str) -> str:
        return name

    @app.get("/api/broken")
    async def broken() -> None:
        raise RuntimeError("secret text")

    kept = Kept()
    measured = metrics.Metrics(kept, every=60)
    app.add_middleware(metrics.Measured, metrics=measured)
    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        await client.get("/api/files/private-name")
        await client.get("/nowhere/private-name")
        await client.request("BREW", "/api/broken")
        await client.get("/api/broken")
    measured.close()
    counts = [p for p in kept.batches[-1] if p.name == "http_request_seconds_count"]
    seen = {(p.labels["route"], p.labels["method"], p.labels["status"]) for p in counts}
    assert ("/api/files/{name}", "GET", "200") in seen
    assert ("unmatched", "GET", "404") in seen
    assert ("/api/broken", "GET", "500") in seen
    assert any(method == "other" for _, method, _ in seen)
    assert "private-name" not in str(kept.batches)


async def test_what_is_not_a_request_passes_through() -> None:
    called: list[str] = []

    async def app(scope: metrics.Scope, receive: metrics.Receive, send: metrics.Send) -> None:
        called.append(scope["type"])

    async def nothing() -> metrics.Message:
        return {}

    async def ignore(message: metrics.Message) -> None:
        pass

    measured = metrics.Metrics(Kept(), every=60)
    await metrics.Measured(app, measured)({"type": "lifespan"}, nothing, ignore)
    measured.close()
    assert called == ["lifespan"]


def test_it_is_off_until_a_provider_is_set() -> None:
    settings = Settings(_env_file=None, database_url="postgresql+psycopg://x/test")  # pyright: ignore[reportCallIssue]
    assert metrics.install(settings) is None
    on = metrics.install(settings.model_copy(update={"metrics_provider": "victoriametrics"}))
    assert on
    on.close()


def test_the_text_format_escapes_a_label() -> None:
    measured = metrics.Metrics(Kept(), every=60)
    measured.close()
    measured.count("a_total", route='x"y\\z\n')
    line = exposition(measured._take(), timed=False)  # pyright: ignore[reportPrivateUsage]
    assert 'route="x\\"y\\\\z\\n"' in line
