"""Log lines go to the chosen platform from a background thread, cleaned, and never block."""

import json
import logging
import threading
import time
from collections.abc import Iterator, Sequence

import pytest

from app import logs
from app.config import Settings
from app.logs import Shipping
from app.main import create_app
from app.platforms import PlatformError
from app.platforms.logs import Line
from app.platforms.logs.victorialogs import VictoriaLogs


class Fake:
    def __init__(self) -> None:
        self.batches: list[list[Line]] = []
        self.error: Exception | None = None
        self.gate: threading.Event | None = None
        self.got = threading.Event()

    async def send(self, lines: Sequence[Line]) -> None:
        self.got.set()
        if self.gate:
            self.gate.wait(5)
        if self.error:
            raise self.error
        self.batches.append(list(lines))

    @property
    def lines(self) -> list[Line]:
        return [line for batch in self.batches for line in batch]


@pytest.fixture
def logger() -> Iterator[logging.Logger]:
    found = logging.getLogger("test.shipping")
    found.setLevel(logging.DEBUG)
    found.propagate = False
    yield found
    found.handlers.clear()


def shipping(logger: logging.Logger, fake: Fake, **options: float) -> Shipping:
    handler = Shipping(fake, **options)  # pyright: ignore[reportArgumentType]
    logger.addHandler(handler)
    return handler


def test_lines_are_sent_in_batches_with_their_fields(logger: logging.Logger) -> None:
    fake = Fake()
    handler = shipping(logger, fake, batch=2)
    logger.info("first %s", 1, extra={"job": "send", "count": 3, "skipped": object()})
    logger.warning("second")
    logger.critical("third")
    handler.close()
    assert [len(batch) for batch in fake.batches] == [2, 1]
    first = fake.lines[0]
    assert (first.level, first.logger, first.message) == ("info", "test.shipping", "first 1")
    assert first.fields == {"job": "send", "count": "3"}
    assert [line.level for line in fake.lines] == ["info", "warning", "critical"]


def test_lines_go_out_while_the_app_runs(logger: logging.Logger) -> None:
    fake = Fake()
    handler = shipping(logger, fake, every=0.01)
    logger.info("running")
    assert fake.got.wait(5)
    handler.close()


def test_every_line_is_cleaned_before_it_leaves(logger: logging.Logger) -> None:
    fake = Fake()
    handler = shipping(logger, fake)
    logger.info(
        "mail to %s",
        "reader@example.com",
        extra={"phone_to": "+15551234567", "note": "token=hunter2", "api_key": "hunter2"},
    )
    handler.close()
    [line] = fake.lines
    sent = json.dumps(line.document)
    assert "reader" not in sent and "555" not in sent and "hunter2" not in sent
    assert line.fields["api_key"] == "[secret]"


def test_an_error_is_sent_as_its_type_and_frames_without_its_text(logger: logging.Logger) -> None:
    fake = Fake()
    handler = shipping(logger, fake)
    try:
        try:
            raise KeyError("private inner words")
        except KeyError as inner:
            raise ValueError("private outer words") from inner
    except ValueError:
        logger.exception("crashed", stack_info=True)
    handler.close()
    [line] = fake.lines
    assert line.fields["error"] == "ValueError from KeyError"
    assert "test_logs.py" in line.fields["stack"]
    assert "private" not in json.dumps(line.document)


def test_a_line_that_cannot_be_formatted_is_still_sent(logger: logging.Logger) -> None:
    fake = Fake()
    handler = Shipping(fake)
    # Given to the handler alone: pytest's own log capture would raise on this line.
    handler.handle(logging.LogRecord("app.x", logging.INFO, "", 0, "%d items", ("many",), None))
    handler.close()
    assert fake.lines[0].message == "%d items"


def test_a_long_line_is_cut(logger: logging.Logger) -> None:
    fake = Fake()
    handler = shipping(logger, fake)
    logger.info("word " * 10_000, extra={f"f{n}": "v" * 5000 for n in range(40)})
    handler.close()
    [line] = fake.lines
    assert len(line.message) == logs.MESSAGE
    assert len(line.fields) == logs.FIELDS
    assert max(len(value) for value in line.fields.values()) <= logs.VALUE


def test_a_full_queue_drops_lines_and_says_how_many(logger: logging.Logger) -> None:
    fake = Fake()
    fake.gate = threading.Event()
    handler = shipping(logger, fake, size=2, every=0.01)
    logger.info("taken")
    assert fake.got.wait(5)
    started = time.monotonic()
    for number in range(5):
        logger.info("line %d", number)
    assert time.monotonic() - started < 1
    assert handler.dropped == 3
    fake.gate.set()
    handler.close()
    assert "3 log lines were dropped" in [line.message for line in fake.lines]


def test_a_platform_that_fails_loses_lines_and_says_so_once_per_batch(
    logger: logging.Logger, caplog: pytest.LogCaptureFixture
) -> None:
    fake = Fake()
    fake.error = PlatformError("Fake", 500, "boom")
    handler = shipping(logger, fake)
    logger.info("lost")
    handler.close()
    assert "1 log lines not sent: Fake 500 boom" in caplog.text


def test_its_own_lines_and_the_http_client_are_not_shipped() -> None:
    fake = Fake()
    handler = Shipping(fake)
    for name in ("app.logs", "httpx", "httpcore.connection", "app.ok"):
        handler.handle(logging.LogRecord(name, logging.ERROR, "", 0, "x", None, None))
    handler.close()
    assert [line.logger for line in fake.lines] == ["app.ok"]


def test_logs_are_off_until_a_provider_is_named(settings: Settings) -> None:
    before = list(logging.getLogger().handlers)
    assert create_app(settings).state.logs is None
    assert logging.getLogger().handlers == before


def test_install_covers_uvicorn_and_close_takes_it_all_back(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, access = logging.getLogger(), logging.getLogger("uvicorn.access")
    server = logging.getLogger("uvicorn")
    monkeypatch.setattr(access, "propagate", False)
    # Another test may have started uvicorn, which changes this for the whole process.
    monkeypatch.setattr(server, "propagate", True)
    monkeypatch.setattr(root, "handlers", [])
    level = root.level
    found = logs.install(settings.model_copy(update={"logs_provider": "victorialogs"}))
    assert found is not None
    assert isinstance(found.shipper, VictoriaLogs)
    assert found in root.handlers and found in access.handlers
    # This one reaches root by itself, so a second handler would ship its lines twice.
    assert found not in server.handlers
    # Warnings still reach the console, which Python did by itself while root had no handler.
    assert any(type(handler) is logging.StreamHandler for handler in root.handlers)
    assert root.level == logging.INFO
    logs.remove(found)
    assert root.handlers == [] and found not in access.handlers
    assert root.level == level


def test_the_app_starts_with_logs_on(settings: Settings) -> None:
    app = create_app(settings.model_copy(update={"logs_provider": "victorialogs"}))
    assert app.state.logs is not None
    logs.remove(app.state.logs)


def test_a_root_logger_that_shows_more_keeps_its_level(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = logging.getLogger()
    monkeypatch.setattr(root, "level", logging.DEBUG)
    found = logs.install(settings.model_copy(update={"logs_provider": "victorialogs"}))
    assert found is not None
    assert root.level == logging.DEBUG
    logs.remove(found)


async def test_the_app_stops_shipping_when_it_stops(settings: Settings) -> None:
    app = create_app(settings.model_copy(update={"logs_provider": "victorialogs"}))
    async with app.router.lifespan_context(app):
        assert app.state.logs in logging.getLogger().handlers
    assert app.state.logs not in logging.getLogger().handlers
