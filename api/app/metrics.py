"""Sends counts, levels and timings from a background thread. See docs/operations.md.

Off until METRICS_PROVIDER is set. Measuring only puts an entry in a bounded queue: when that is
full the entry is dropped and counted. A label comes from the code, never from a user.
"""

import asyncio
import logging
import os
import queue
import socket
import threading
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Literal

import httpx
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.alerts import describe
from app.config import Settings
from app.platforms import connect, hide_addresses
from app.platforms.metrics import Meter, Point

log = logging.getLogger("app.metrics")
# Seconds the app waits at its end for the last batch.
CLOSE = 5.0
METHODS = {"GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"}
Kind = Literal["counter", "gauge", "timing"]
Entry = tuple[Kind, str, float, tuple[tuple[str, str], ...]]
Key = tuple[str, tuple[tuple[str, str], ...]]


@dataclass
class Series:
    kind: Literal["counter", "gauge"]
    value: float = 0.0
    change: float = 0.0
    # A highest value is that of one batch only.
    resets: bool = False


class Metrics:
    def __init__(
        self,
        meter: Meter,
        http: httpx.AsyncClient | None = None,
        *,
        size: int = 10_000,
        most: int = 2_000,
        every: float = 10.0,
    ) -> None:
        self.dropped = 0
        self.meter = meter
        self._http = http
        self._most = most
        self._every = every
        # Tells processes apart, so that one's totals do not overwrite another's.
        self._instance = f"{socket.gethostname()}-{os.getpid()}"
        self._started = datetime.now(UTC)
        self._series: dict[Key, Series] = {}
        self._queue: queue.Queue[Entry] = queue.Queue(size)
        self._stop = threading.Event()
        self._thread = threading.Thread(
            target=lambda: asyncio.run(self._run()), name="metrics", daemon=True
        )
        self._thread.start()

    def count(self, name: str, by: float = 1, **labels: str) -> None:
        self._put("counter", name, by, labels)

    def gauge(self, name: str, value: float, **labels: str) -> None:
        self._put("gauge", name, value, labels)

    def timing(self, name: str, seconds: float, **labels: str) -> None:
        """Sent as how many, their sum and the highest."""
        self._put("timing", name, seconds, labels)

    def close(self) -> None:
        self._stop.set()
        self._thread.join(CLOSE)

    def _put(self, kind: Kind, name: str, value: float, labels: dict[str, str]) -> None:
        try:
            self._queue.put_nowait((kind, name, value, tuple(sorted(labels.items()))))
        except queue.Full:
            self.dropped += 1

    async def _run(self) -> None:
        while True:
            stopping = self._stop.wait(self._every)
            points = self._take()
            if points:
                try:
                    await self.meter.send(points)
                except Exception as error:
                    log.warning("%d metrics not sent: %s", len(points), describe(error))
            if stopping:
                break
        if self._http:
            await self._http.aclose()

    def _take(self) -> list[Point]:
        # Only what is there now, so a busy app cannot keep this from sending.
        for _ in range(self._queue.qsize()):
            self._add(*self._queue.get_nowait())
        dropped, self.dropped = self.dropped, 0
        if dropped:
            self._add("counter", "metrics_dropped_total", dropped, ())
        now = datetime.now(UTC)
        points: list[Point] = []
        for (name, labels), series in self._series.items():
            change = series.change if series.kind == "counter" else series.value
            tags = dict(labels) | {"instance": self._instance}
            points.append(Point(name, series.kind, series.value, change, now, self._started, tags))
            series.change = 0.0
            if series.resets:
                series.value = 0.0
        return points

    def _add(
        self, kind: Kind, name: str, value: float, labels: tuple[tuple[str, str], ...]
    ) -> None:
        if kind == "timing":
            self._add("counter", f"{name}_count", 1, labels)
            self._add("counter", f"{name}_sum", value, labels)
            highest = self._find(f"{name}_max", labels, "gauge")
            if highest:
                highest.value = max(highest.value, value)
                highest.resets = True
        elif series := self._find(name, labels, kind):
            if kind == "counter":
                series.value += value
                series.change += value
            else:
                series.value = value

    def _find(
        self, name: str, labels: tuple[tuple[str, str], ...], kind: Literal["counter", "gauge"]
    ) -> Series | None:
        key = (name, labels)
        if key not in self._series:
            if len(self._series) >= self._most:
                return None
            self._series[key] = Series(kind)
        return self._series[key]


class Measured:
    """Times each request by its route template, method and status."""

    def __init__(self, app: ASGIApp, metrics: Metrics) -> None:
        self.app = app
        self.metrics = metrics

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        status = 500

        async def watching(message: Message) -> None:
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
            await send(message)

        began = time.perf_counter()
        try:
            await self.app(scope, receive, watching)
        finally:
            # The template, never the path: a path can hold user data.
            route = getattr(scope.get("route"), "path", "unmatched")
            method = scope["method"] if scope["method"] in METHODS else "other"
            self.metrics.timing(
                "http_request_seconds",
                time.perf_counter() - began,
                route=route,
                method=method,
                status=str(status),
            )


def install(settings: Settings) -> Metrics | None:
    if not settings.metrics_provider:
        return None
    hide_addresses()
    http = httpx.AsyncClient(timeout=10)
    return Metrics(connect("metrics", settings.metrics_provider, http, Meter), http)
