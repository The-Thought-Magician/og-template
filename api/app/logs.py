"""Ships the app's log lines to a platform from a background thread. See docs/operations.md.

Off until LOGS_PROVIDER is set. Logging a line only puts it in a bounded queue: when that is
full the line is dropped and counted. The thread cleans each line (app/redact.py) and sends them
in batches. An error is sent as its type and stack frames, never its text, which can quote data.
"""

import asyncio
import logging
import queue
import threading
import traceback
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from types import TracebackType

import httpx

from app.alerts import describe
from app.config import Settings
from app.platforms import connect
from app.platforms.logs import Level, Line, Shipper
from app.redact import PRIVATE_NAME, SECRET, clean

log = logging.getLogger("app.logs")
# Shipping these would make each batch cause more lines.
SKIPPED = ("app.logs", "httpx", "httpcore")
# Loggers that uvicorn keeps away from the root logger.
UVICORN = ("uvicorn", "uvicorn.access")
# Characters and counts of one line. RAW bounds the work of cleaning it.
RAW = 20_000
MESSAGE = 4_000
VALUE = 2_000
FIELDS = 20
FRAMES = 30
# Seconds the app waits at its end for the last lines.
CLOSE = 5.0
_STANDARD = {*vars(logging.makeLogRecord({})), "message", "asctime", "taskName", "color_message"}


@dataclass(frozen=True)
class Raw:
    line: Line
    error: str
    stack: str


class Shipping(logging.Handler):
    def __init__(
        self,
        shipper: Shipper,
        http: httpx.AsyncClient | None = None,
        *,
        size: int = 10_000,
        batch: int = 100,
        every: float = 1.0,
    ) -> None:
        super().__init__()
        self.shipper = shipper
        self.dropped = 0
        self.console: logging.Handler | None = None
        self.previous_level = logging.WARNING
        self._http = http
        self._batch = batch
        self._every = every
        self._queue: queue.Queue[Raw] = queue.Queue(size)
        self._stop = threading.Event()
        self._thread = threading.Thread(
            target=lambda: asyncio.run(self._ship()), name="logs", daemon=True
        )
        self._thread.start()

    def emit(self, record: logging.LogRecord) -> None:
        if record.name.startswith(SKIPPED):
            return
        try:
            self._queue.put_nowait(_raw(record))
        except queue.Full:
            self.dropped += 1

    def close(self) -> None:
        self._stop.set()
        self._thread.join(CLOSE)
        super().close()

    async def _ship(self) -> None:
        while True:
            stopping = self._stop.wait(self._every)
            while lines := self._take():
                try:
                    await self.shipper.send(lines)
                except Exception as error:
                    log.warning("%d log lines not sent: %s", len(lines), describe(error))
            if stopping:
                break
        if self._http:
            await self._http.aclose()

    def _take(self) -> list[Line]:
        lines: list[Line] = []
        while len(lines) < self._batch and not self._queue.empty():
            lines.append(_cleaned(self._queue.get_nowait()))
        with self.lock or threading.Lock():
            dropped, self.dropped = self.dropped, 0
        if dropped:
            message = f"{dropped} log lines were dropped"
            lines.append(Line(datetime.now(UTC), "warning", log.name, message))
        return lines


def _level(number: int) -> Level:
    if number >= logging.CRITICAL:
        return "critical"
    if number >= logging.ERROR:
        return "error"
    if number >= logging.WARNING:
        return "warning"
    return "info" if number >= logging.INFO else "debug"


def _chain(error: BaseException | None) -> list[str]:
    names: list[str] = []
    while error and len(names) < 5:
        names.append(type(error).__name__)
        error = error.__cause__ or (None if error.__suppress_context__ else error.__context__)
    return names


def _frames(trace: TracebackType | None) -> str:
    found = traceback.extract_tb(trace)[-FRAMES:]
    return "\n".join(f"{frame.filename}:{frame.lineno} {frame.name}" for frame in found)


def _raw(record: logging.LogRecord) -> Raw:
    """What a record holds, taken on the calling thread while its objects are unchanged."""
    try:
        message = record.getMessage()
    except Exception:
        message = str(record.msg)
    fields = {
        name: str(value)[:RAW]
        for name, value in vars(record).items()
        if name not in _STANDARD and isinstance(value, str | int | float)
    }
    _, error, trace = record.exc_info or (None, None, None)
    line = Line(
        datetime.fromtimestamp(record.created, UTC),
        _level(record.levelno),
        record.name,
        message[:RAW],
        dict(list(fields.items())[:FIELDS]),
    )
    return Raw(line, " from ".join(_chain(error)), _frames(trace))


def _cleaned(raw: Raw) -> Line:
    fields = {
        name: SECRET if PRIVATE_NAME.search(name) else clean(value)[:VALUE]
        for name, value in raw.line.fields.items()
    }
    # Type names and frames come from the code, so they need no cleaning.
    if raw.error:
        fields |= {"error": raw.error, "stack": raw.stack[-VALUE:]}
    return replace(raw.line, message=clean(raw.line.message)[:MESSAGE], fields=fields)


def install(settings: Settings) -> Shipping | None:
    if not settings.logs_provider:
        return None
    http = httpx.AsyncClient(timeout=10)
    handler = Shipping(connect("logs", settings.logs_provider, http, Shipper), http)
    handler.setLevel(settings.logs_level)
    root = logging.getLogger()
    if not root.handlers:
        # Python shows warnings by itself only while the root logger has no handler.
        handler.console = logging.StreamHandler()
        handler.console.setLevel(logging.WARNING)
        root.addHandler(handler.console)
    root.addHandler(handler)
    for name in UVICORN:
        if not logging.getLogger(name).propagate:
            logging.getLogger(name).addHandler(handler)
    handler.previous_level = root.level
    if root.getEffectiveLevel() > handler.level:
        root.setLevel(handler.level)
    return handler


def remove(handler: Shipping) -> None:
    handler.close()
    root = logging.getLogger()
    for logger in (root, *map(logging.getLogger, UVICORN)):
        logger.removeHandler(handler)
    if handler.console:
        root.removeHandler(handler.console)
    root.setLevel(handler.previous_level)
