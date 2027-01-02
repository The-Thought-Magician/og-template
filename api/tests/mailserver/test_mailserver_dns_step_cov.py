"""The DNS step's other paths: a CNAME written with or without its trailing dot is the same record;
a zone that does not keep a written record is reported; the own backend commits the key it makes;
the run function with the Stalwart backend, with the own database, and with each refusal; and the
command line entry point. The fake DNS platform and backend come from test_mailserver_dns_step.py's
pattern, and the own backend reads the test database."""

import os
import runpy
import sys
from typing import Any, cast

import pytest

from app.mailserver import dns_step
from app.mailserver.backend import BackendError, DomainKey
from app.mailserver.settings_dns import DnsStepSettings
from app.mailserver.settings_mail import MailserverSettings
from app.platforms import PlatformError
from app.platforms.dns import Change, Record
from tests.mailserver.test_mailserver_dns_step import FakeBackend, FakeDns, expected


class DroppingDns(FakeDns):
    """Accepts a write and keeps nothing: the zone reads back without the record."""

    async def apply(self, zone: str, change: Change) -> None:
        assert change.after is not None
        self.applied.append(change.after)


class FakeSession:
    def __init__(self) -> None:
        self.commits = 0

    async def commit(self) -> None:
        self.commits += 1


class RefusingBackend(FakeBackend):
    async def domain_key(self, domain: str) -> DomainKey | None:
        raise BackendError("the backend is down")


def _settings(monkeypatch: pytest.MonkeyPatch, hostname: str = "mx.example.com") -> None:
    monkeypatch.setattr(
        dns_step, "MailserverSettings", lambda: MailserverSettings(hostname=hostname)
    )
    monkeypatch.setattr(dns_step, "DnsStepSettings", lambda: DnsStepSettings(provider="fake"))


def _connect(monkeypatch: pytest.MonkeyPatch, dns: FakeDns) -> None:
    monkeypatch.setattr(dns_step, "connect", lambda feature, name, http, kind: dns)


def test_a_cname_with_a_trailing_dot_is_the_same_record_as_without() -> None:
    plan = dns_step.make_plan(
        [Record("www", "CNAME", "target.example.net.")],
        [Record("www", "CNAME", "target.example.net")],
    )
    assert plan.changes == []
    assert plan.conflicts == []


async def test_a_dry_run_without_a_dkim_key_says_so(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    dns = FakeDns([])
    parsed = dns_step.build_parser().parse_args(["--domain", "example.com"])
    _connect(monkeypatch, dns)
    code = await dns_step._step(
        parsed,
        FakeBackend(None),
        MailserverSettings(hostname="mx.example.com"),
        DnsStepSettings(provider="fake"),
        cast(Any, None),
        None,
    )
    assert code == 0
    assert "No DKIM record: the domain has no public key yet." in capsys.readouterr().out


async def test_a_zone_that_does_not_keep_a_written_record_is_reported(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    dns = DroppingDns([])
    parsed = dns_step.build_parser().parse_args(["--domain", "example.com", "--yes"])
    _connect(monkeypatch, dns)
    code = await dns_step._step(
        parsed,
        FakeBackend("PUB"),
        MailserverSettings(hostname="mx.example.com"),
        DnsStepSettings(provider="fake"),
        cast(Any, None),
        None,
    )
    assert code == 1
    assert len(dns.applied) == len(expected())
    assert "Some records are missing in the zone. Check it by hand." in capsys.readouterr().out


async def test_the_own_backend_commits_the_key_it_makes_before_the_plan(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    dns = FakeDns([])
    session = FakeSession()
    parsed = dns_step.build_parser().parse_args(["--domain", "example.com", "--yes"])
    _connect(monkeypatch, dns)
    code = await dns_step._step(
        parsed,
        FakeBackend(None),
        MailserverSettings(hostname="mx.example.com"),
        DnsStepSettings(provider="fake"),
        cast(Any, None),
        cast(Any, session),
    )
    assert code == 0
    assert session.commits == 1


async def test_run_refuses_a_hostname_that_is_still_localhost(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _settings(monkeypatch, hostname="localhost")
    assert await dns_step.run(["--domain", "example.com"]) == 2
    assert "Set MAILSERVER_HOSTNAME" in capsys.readouterr().out


async def test_run_with_the_stalwart_backend_plans_against_its_domain_key(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _settings(monkeypatch)
    dns = FakeDns([])
    monkeypatch.setattr(dns_step, "Stalwart", lambda http, settings, quota: FakeBackend("PUB"))
    _connect(monkeypatch, dns)
    code = await dns_step.run(["--domain", "Example.COM", "--backend", "stalwart"])
    assert code == 0
    assert "Nothing was written" in capsys.readouterr().out
    assert dns.applied == []


async def test_run_with_the_own_backend_reads_the_database_and_writes_nothing(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tables: None,
) -> None:
    _settings(monkeypatch)
    monkeypatch.setenv("DATABASE_URL", os.environ["TEST_DATABASE_URL"])
    dns = FakeDns([])
    _connect(monkeypatch, dns)
    code = await dns_step.run(["--domain", "example.com"])
    assert code == 0
    assert dns.applied == []
    assert "No DKIM record" in capsys.readouterr().out


async def test_run_prints_a_backend_refusal_and_returns_1(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _settings(monkeypatch)
    monkeypatch.setattr(dns_step, "Stalwart", lambda http, settings, quota: RefusingBackend("PUB"))
    assert await dns_step.run(["--domain", "example.com", "--backend", "stalwart"]) == 1
    assert "the backend is down" in capsys.readouterr().out


async def test_run_prints_a_platform_refusal_with_its_status_and_code_and_returns_1(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _settings(monkeypatch)
    monkeypatch.setattr(dns_step, "Stalwart", lambda http, settings, quota: FakeBackend("PUB"))

    def refuse(feature: str, name: str, http: object, kind: object) -> FakeDns:
        raise PlatformError("namecheap", 403, "denied")

    monkeypatch.setattr(dns_step, "connect", refuse)
    assert await dns_step.run(["--domain", "example.com", "--backend", "stalwart"]) == 1
    assert "namecheap refused the call (status 403, code denied)." in capsys.readouterr().out


async def test_run_prints_a_value_error_and_returns_1(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _settings(monkeypatch)
    monkeypatch.setattr(dns_step, "Stalwart", lambda http, settings, quota: FakeBackend("PUB"))

    def bad(feature: str, name: str, http: object, kind: object) -> FakeDns:
        raise ValueError("the zone name is not valid")

    monkeypatch.setattr(dns_step, "connect", bad)
    assert await dns_step.run(["--domain", "example.com", "--backend", "stalwart"]) == 1
    assert "the zone name is not valid" in capsys.readouterr().out


def test_main_returns_the_code_of_the_run(monkeypatch: pytest.MonkeyPatch) -> None:
    _settings(monkeypatch, hostname="localhost")
    assert dns_step.main(["--domain", "example.com"]) == 2


def test_running_the_module_exits_with_the_code_of_the_run(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("MAILSERVER_HOSTNAME", "localhost")
    monkeypatch.setattr(sys, "argv", ["dns_step", "--domain", "example.com"])
    with pytest.raises(SystemExit) as raised:
        runpy.run_module("app.mailserver.dns_step", run_name="__main__")
    assert raised.value.code == 2
    assert "Set MAILSERVER_HOSTNAME" in capsys.readouterr().out
