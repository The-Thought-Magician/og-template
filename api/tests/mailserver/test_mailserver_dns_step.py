"""The DNS step: the plan, the dry run, and the write with --yes. A fake DNS platform holds the
zone."""

from datetime import UTC, datetime
from typing import ClassVar

import httpx
import pytest

from app.mailserver import dns_step, domains
from app.mailserver.backend import DomainKey
from app.mailserver.settings_dns import DnsStepSettings
from app.mailserver.settings_mail import MailserverSettings
from app.platforms.dns import Change, Record

NOW = datetime(2027, 1, 1, tzinfo=UTC)


class FakeDns:
    shared_ttl = False

    def __init__(self, records: list[Record]) -> None:
        self.zone = list(records)
        self.applied: list[Record] = []

    async def records(self, zone: str) -> list[Record]:
        return list(self.zone)

    async def apply(self, zone: str, change: Change) -> None:
        assert change.after is not None, "these tests only add records"
        self.applied.append(change.after)
        self.zone.append(change.after)


class FakeBackend:
    name: ClassVar[str] = "fake"

    def __init__(self, public: str | None) -> None:
        self.public = public
        self.ensured = False

    async def domain_key(self, domain: str) -> DomainKey | None:
        return DomainKey(domain, "mail", self.public) if self.public else None

    async def ensure_domain(self, domain: str) -> DomainKey:
        self.ensured = True
        return DomainKey(domain, "mail", "PUB")

    async def create_account(self, address: str, password: str) -> None:
        raise NotImplementedError


def expected(public: str | None = "PUB", when: datetime = NOW) -> list[Record]:
    values = domains.expected_records("mx.example.com", "example.com", "mail", public, when)
    return dns_step.desired(values)


def test_desired_splits_names_types_and_the_mx_priority() -> None:
    records = expected()
    mx = [r for r in records if r.type == "MX"]
    assert [(r.name, r.priority, r.value) for r in mx] == [("@", 10, "mx.example.com")]
    assert ("mail._domainkey", "TXT") in {(r.name, r.type) for r in records}


def test_a_record_already_there_is_not_added() -> None:
    wanted = expected()
    plan = dns_step.make_plan(list(wanted), wanted)
    assert plan.changes == []
    assert plan.conflicts == []


def test_missing_records_are_added() -> None:
    wanted = expected()
    plan = dns_step.make_plan([], wanted)
    assert len(plan.changes) == len(wanted)
    assert all(change.before is None for change in plan.changes)


def test_a_second_spf_record_is_a_conflict_and_nothing_is_planned() -> None:
    wanted = expected()
    current = [Record("@", "TXT", "v=spf1 include:_spf.example.net ~all")]
    plan = dns_step.make_plan(current, wanted)
    assert plan.conflicts == ["@ TXT v=spf1 include:_spf.example.net ~all"]


def test_a_new_mta_sts_id_is_not_a_change() -> None:
    wanted = expected(when=NOW)
    current = [Record("_mta-sts", "TXT", "v=STSv1; id=20260101000000")]
    plan = dns_step.make_plan(current, wanted)
    assert not any(c.record.name == "_mta-sts" for c in plan.changes)
    assert plan.conflicts == []


def test_the_mx_priority_inside_the_value_is_understood() -> None:
    wanted = expected()
    current = [Record("@", "MX", "10 mx.example.com.")]
    plan = dns_step.make_plan(current, wanted)
    assert not any(c.record.type == "MX" for c in plan.changes)


async def _run(
    args: list[str], backend: FakeBackend, dns: FakeDns, monkeypatch: pytest.MonkeyPatch
) -> int:
    monkeypatch.setattr(dns_step, "connect", lambda feature, name, http, kind: dns)
    parsed = dns_step.build_parser().parse_args(args)
    mail = MailserverSettings(hostname="mx.example.com")
    step = DnsStepSettings(provider="fake")
    async with httpx.AsyncClient() as http:
        return await dns_step._step(parsed, backend, mail, step, http, None)


async def test_a_dry_run_prints_and_writes_nothing(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    dns = FakeDns([])
    code = await _run(["--domain", "example.com"], FakeBackend("PUB"), dns, monkeypatch)
    assert code == 0
    assert dns.applied == []
    assert "Nothing was written" in capsys.readouterr().out


async def test_yes_writes_the_planned_records_and_checks_them(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    dns = FakeDns([])
    backend = FakeBackend("PUB")
    code = await _run(["--domain", "example.com", "--yes"], backend, dns, monkeypatch)
    assert code == 0
    assert len(dns.applied) == len(expected())
    assert backend.ensured is False


async def test_yes_makes_the_key_first_when_there_is_none(monkeypatch: pytest.MonkeyPatch) -> None:
    dns = FakeDns([])
    backend = FakeBackend(None)
    code = await _run(["--domain", "example.com", "--yes"], backend, dns, monkeypatch)
    assert code == 0
    assert backend.ensured is True
    assert any(r.name == "mail._domainkey" for r in dns.applied)


async def test_a_conflict_stops_the_write(monkeypatch: pytest.MonkeyPatch) -> None:
    dns = FakeDns([Record("@", "TXT", "v=spf1 ~all")])
    code = await _run(["--domain", "example.com", "--yes"], FakeBackend("PUB"), dns, monkeypatch)
    assert code == 1
    assert dns.applied == []


async def test_a_missing_provider_refuses_before_anything_runs(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    mail = MailserverSettings(hostname="mx.example.com")
    monkeypatch.setattr(dns_step, "MailserverSettings", lambda: mail)
    monkeypatch.setattr(dns_step, "DnsStepSettings", lambda: DnsStepSettings(provider=""))
    assert await dns_step.run(["--domain", "example.com"]) == 2
    assert "MAILSERVER_DNS_PROVIDER" in capsys.readouterr().out
