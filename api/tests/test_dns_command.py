"""The owner's `python -m app.dns`: a plan first, and a write only with --yes."""

import json
import runpy
from pathlib import Path
from typing import Any

import httpx
import pytest

from app import secrets
from app.dns import run

ZONE = "example.com"


def row(number: int, content: str, kind: str = "A", ttl: int = 300) -> dict[str, Any]:
    name = f"www.{ZONE}"
    return {"id": str(number), "name": name, "type": kind, "content": content, "ttl": ttl}


class Zone:
    def __init__(self, *rows: dict[str, Any], refuses: bool = False) -> None:
        self.rows = list(rows)
        self.refuses = refuses
        self.writes: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if request.method != "GET":
            self.writes.append(request)
            return httpx.Response(403 if self.refuses else 200, json={"success": True})
        page = {"success": True, "result": self.rows, "result_info": {"total_pages": 1}}
        return httpx.Response(200, json=page)


@pytest.fixture(autouse=True)
def settings(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # Away from api/.env.
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("DNS_PROVIDER", "cloudflare")
    monkeypatch.setenv("CLOUDFLARE_DNS_TOKEN", "test-token")
    monkeypatch.setenv("CLOUDFLARE_ZONE_ID", "zone-id")


async def command(zone: Zone, line: str) -> int:
    async with httpx.AsyncClient(transport=httpx.MockTransport(zone)) as http:
        return await run([str(word) for word in line.split()], http)


async def test_list_prints_every_record(capsys: pytest.CaptureFixture[str]) -> None:
    mx = row(2, "mail.example.com", "MX") | {"priority": 10}
    assert await command(Zone(row(1, "192.0.2.1"), mx), f"list {ZONE}") == 0
    assert capsys.readouterr().out.splitlines() == [
        "www A 192.0.2.1 (TTL 300)",
        "www MX mail.example.com (TTL 300, priority 10)",
    ]


@pytest.mark.parametrize(
    ("line", "before", "after"),
    [
        (f"add {ZONE} www A 192.0.2.9", ["192.0.2.1"], ["192.0.2.1", "192.0.2.9"]),
        (f"change {ZONE} www A 192.0.2.1 --to 192.0.2.9", ["192.0.2.1"], ["192.0.2.9"]),
        (f"remove {ZONE} www A 192.0.2.1", ["192.0.2.1"], []),
    ],
)
async def test_without_yes_it_shows_before_and_after_and_writes_nothing(
    line: str, before: list[str], after: list[str], capsys: pytest.CaptureFixture[str]
) -> None:
    zone = Zone(row(1, "192.0.2.1"))
    assert await command(zone, line) == 0
    text = capsys.readouterr().out
    shown_before, shown_after = text.split("After:")
    assert [v for v in ("192.0.2.1", "192.0.2.9") if v in shown_before] == before
    assert [v for v in ("192.0.2.1", "192.0.2.9") if v in shown_after] == after
    assert "Nothing was changed" in text
    assert not zone.writes


async def test_with_yes_it_prints_the_zone_as_a_backup_then_writes(
    capsys: pytest.CaptureFixture[str],
) -> None:
    zone = Zone(row(1, "192.0.2.1"), row(2, "keep this", "TXT"))
    line = f"change {ZONE} www A 192.0.2.1 --to 192.0.2.9 --ttl 60 --yes"
    assert await command(zone, line) == 0
    text = capsys.readouterr().out
    assert "keep this" in text.split("The zone before this change:")[1]
    assert text.rstrip().endswith("Done.")
    assert [json.loads(r.content) for r in zone.writes] == [{"content": "192.0.2.9", "ttl": 60}]


async def test_a_platform_with_one_ttl_per_name_shows_it_on_every_value(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("DNS_PROVIDER", "gandi")
    monkeypatch.setenv("GANDI_TOKEN", "test-token")
    sets = [{"rrset_name": "www", "rrset_type": "A", "rrset_ttl": 300, "rrset_values": ["a"]}]
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda _: httpx.Response(200, json=sets))
    ) as http:
        words = [str(word) for word in f"add {ZONE} www A b --ttl 60".split()]
        assert await run(words, http) == 0
    after = capsys.readouterr().out.split("After:")[1]
    assert "www A a (TTL 60)" in after
    assert "www A b (TTL 60)" in after


async def test_a_change_can_give_a_new_priority() -> None:
    zone = Zone(row(1, "m.example.com", "MX") | {"priority": 10})
    line = f"change {ZONE} www MX m.example.com --to m.example.com --priority 5 --yes"
    assert await command(zone, line) == 0
    assert json.loads(zone.writes[0].content)["priority"] == 5


async def test_the_priority_picks_between_two_records_of_the_same_value(
    capsys: pytest.CaptureFixture[str],
) -> None:
    pair = [row(n, "m.example.com", "MX") | {"priority": n * 10} for n in (1, 2)]
    zone = Zone(*pair)
    assert await command(zone, f"remove {ZONE} www MX m.example.com --yes") == 1
    assert "Say which with --priority" in capsys.readouterr().err
    assert await command(zone, f"remove {ZONE} www MX m.example.com --priority 20 --yes") == 0
    assert str(zone.writes[0].url).endswith("/dns_records/2")


@pytest.mark.parametrize(
    ("line", "zone", "message"),
    [
        (f"remove {ZONE} www A 192.0.2.7", Zone(), "There is no such record."),
        (f"add {ZONE} www SRV x --yes", Zone(), "SRV records cannot be written"),
        (
            f"add {ZONE} www A 192.0.2.9 --yes",
            Zone(refuses=True),
            "Cloudflare DNS failed: HTTP 403",
        ),
    ],
)
async def test_a_refusal_is_one_plain_line_and_status_1(
    line: str, zone: Zone, message: str, capsys: pytest.CaptureFixture[str]
) -> None:
    assert await command(zone, line) == 1
    error = capsys.readouterr().err
    assert message in error
    assert "test-token" not in error


@pytest.mark.parametrize(
    ("name", "message"),
    [("", "DNS_PROVIDER"), ("nothing", "no dns platform"), ("gandi", "GANDI_TOKEN")],
)
async def test_missing_settings_are_named(
    name: str, message: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("DNS_PROVIDER", name)
    assert await command(Zone(), f"list {ZONE}") == 1
    assert message in capsys.readouterr().err


async def test_a_secret_that_cannot_be_read_is_one_plain_line(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    secrets.value.cache_clear()
    monkeypatch.setenv("CLOUDFLARE_DNS_TOKEN", "secret://dns")
    monkeypatch.setenv("SECRETS_PROVIDER", "")
    assert await command(Zone(), f"list {ZONE}") == 1
    assert "CLOUDFLARE_DNS_TOKEN could not be read" in capsys.readouterr().err


def test_it_runs_from_the_command_line(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("DNS_PROVIDER", "")
    monkeypatch.setattr("sys.argv", ["python -m app.dns", "list", ZONE])
    with pytest.raises(SystemExit) as stopped:
        runpy.run_module("app.dns", run_name="__main__")
    assert stopped.value.code == 1
    assert "DNS_PROVIDER" in capsys.readouterr().err
