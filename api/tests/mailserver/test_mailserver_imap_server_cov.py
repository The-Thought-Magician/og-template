"""The IMAP listener's own paths: the TLS port refuses to start without a certificate, and a
connection that fails inside the session is logged by its kind only and its writer is closed."""

import asyncio
import logging

import pytest

from app.mailserver import imap_server
from tests.mailserver.fakes import FakeWriter, as_writer
from tests.mailserver.test_mailserver_review_imap import Handle, make_shared


class ClosingWriter(FakeWriter):
    def __init__(self) -> None:
        super().__init__()
        self.closed = False

    def close(self) -> None:
        self.closed = True


async def test_tls_port_refuses_to_start_without_a_certificate() -> None:
    with pytest.raises(ValueError, match="MAILSERVER_TLS_CERT_FILE"):
        await imap_server.listen(make_shared(tls=None), 1, host="127.0.0.1", implicit_tls=True)


async def test_failed_connection_is_logged_by_kind_and_closed(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    captured: dict[str, Handle] = {}

    class Broken:
        def __init__(
            self,
            shared: object,
            reader: asyncio.StreamReader,
            writer: asyncio.StreamWriter,
            tls: bool = False,
        ) -> None:
            pass

        async def run(self) -> None:
            raise RuntimeError("the password is hunter2")

    async def fake_start(handle: Handle, **options: object) -> object:
        captured["handle"] = handle
        return object()

    monkeypatch.setattr(imap_server.asyncio, "start_server", fake_start)
    monkeypatch.setattr(imap_server, "Connection", Broken)
    caplog.set_level(logging.ERROR, logger=imap_server.logger.name)
    await imap_server.listen(make_shared(), 1, host="127.0.0.1")
    writer = ClosingWriter()
    await captured["handle"](asyncio.StreamReader(), as_writer(writer))
    assert [record.getMessage() for record in caplog.records] == [
        "IMAP connection failed: RuntimeError"
    ]
    assert "hunter2" not in caplog.text
    assert writer.closed
