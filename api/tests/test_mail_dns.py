import runpy

import httpx
import pytest

from app.platforms import PlatformError
from scripts import mail_dns

DOMAIN = {
    "name": "example.com",
    "capabilities": {"sending": "enabled", "receiving": "enabled"},
    "records": [
        {
            "record": "SPF",
            "name": "send",
            "type": "MX",
            "value": "feedback.example.net",
            "priority": 10,
        },
        {
            "record": "SPF",
            "name": "send",
            "type": "TXT",
            "value": '"v=spf1 include:example.net ~all"',
        },
        {"record": "DKIM", "name": "resend._domainkey", "type": "TXT", "value": "p=abcdef"},
        {
            "record": "Tracking",
            "name": "links.example.com",
            "type": "CNAME",
            "value": "l.example.net",
        },
        {
            "record": "Receiving",
            "name": "@",
            "type": "MX",
            "value": "inbound.example.net",
            "priority": 9,
        },
    ],
}
GOOD = {
    ("send.example.com", "MX"): [(15, "10 Feedback.example.net.")],
    ("send.example.com", "TXT"): [(16, '"v=spf1 include:example.net ~all"')],
    ("resend._domainkey.example.com", "TXT"): [(16, '"p=abc" "def"')],
    ("links.example.com", "CNAME"): [(5, "l.example.net.")],
    ("example.com", "MX"): [(15, "9 inbound.example.net.")],
    ("_dmarc.example.com", "TXT"): [(16, '"v=DMARC1; p=reject"')],
}
Zone = dict[tuple[str, str], list[tuple[int, str]]]


class Internet:
    def __init__(self, zone: Zone, domain: object = DOMAIN, status: int = 0) -> None:
        self.zone, self.domain, self.status = zone, domain, status
        self.requests: list[httpx.Request] = []

    def client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=httpx.MockTransport(self._answer))

    def _answer(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if request.url.host == "api.resend.com":
            return httpx.Response(200, json=self.domain)
        answers = self.zone.get((request.url.params["name"], request.url.params["type"]), [])
        body: dict[str, object] = {"Status": self.status}
        if answers:
            body["Answer"] = [{"type": kind, "data": data} for kind, data in answers]
        return httpx.Response(200, json=body)


@pytest.fixture(autouse=True)
def key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("RESEND_API_KEY", "test-key")


async def report(internet: Internet) -> tuple[int, str]:
    async with internet.client() as http:
        return await mail_dns.report(http, "d-1")


async def test_every_record_in_place() -> None:
    internet = Internet(GOOD)
    code, text = await report(internet)
    assert code == 0
    assert text.count("[ok]") == 6
    assert "MX    example.com  inbound.example.net  priority 9  [ok]" in text
    first, second = internet.requests[:2]
    assert str(first.url) == "https://api.resend.com/domains/d-1"
    assert first.headers["authorization"] == "Bearer test-key"
    assert str(second.url) == "https://cloudflare-dns.com/dns-query?name=send.example.com&type=MX"
    assert second.headers["accept"] == "application/dns-json"
    assert "authorization" not in second.headers


async def test_missing_and_different_records_fail() -> None:
    zone: Zone = {
        ("send.example.com", "TXT"): [(16, '"v=spf1 -all"'), (5, "other.example.net.")],
        ("example.com", "MX"): [(15, "1 mail.other.example."), (15, "9 inbound.example.net.")],
    }
    code, text = await report(Internet(zone))
    assert code == 1
    assert "MX    send.example.com  feedback.example.net  priority 10  [missing]" in text
    assert "TXT   send.example.com  v=spf1 include:example.net ~all  [different]" in text
    assert "priority 9  [another MX comes first]" in text
    assert "Our suggestion" in text and "_dmarc.example.com  v=DMARC1; p=none;  [missing]" in text


async def test_an_mx_that_points_elsewhere_is_different() -> None:
    zone = GOOD | {("example.com", "MX"): [(15, "9 mail.other.example.")]}
    code, text = await report(Internet(zone))
    assert code == 1
    assert "inbound.example.net  priority 9  [different]" in text


async def test_a_missing_dmarc_record_alone_does_not_fail() -> None:
    zone = {key: value for key, value in GOOD.items() if not key[0].startswith("_dmarc")}
    code, _ = await report(Internet(zone))
    assert code == 0


async def test_a_name_that_could_not_be_looked_up() -> None:
    code, text = await report(Internet(GOOD, status=2))
    assert code == 1
    assert "[could not check]" in text


async def test_says_when_receiving_is_off() -> None:
    domain = DOMAIN | {"capabilities": {"receiving": "disabled"}, "records": []}
    code, text = await report(Internet(GOOD, domain))
    assert code == 1
    assert "Receiving is off" in text


async def test_an_api_error_is_a_platform_error(monkeypatch: pytest.MonkeyPatch) -> None:
    transport = httpx.MockTransport(lambda _: httpx.Response(401))
    async with httpx.AsyncClient(transport=transport) as http:
        with pytest.raises(PlatformError):
            await mail_dns.report(http, "d-1")


def test_main_prints_the_report(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    async def fake(http: httpx.AsyncClient, domain_id: str) -> tuple[int, str]:
        return 1, f"report for {domain_id}"

    monkeypatch.setattr(mail_dns, "report", fake)
    assert mail_dns.main(["d-1"]) == 1
    assert capsys.readouterr().out == "report for d-1\n"


@pytest.mark.filterwarnings("ignore::RuntimeWarning")
def test_runs_as_a_script(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("sys.argv", ["mail_dns"])
    with pytest.raises(SystemExit) as caught:
        runpy.run_module("scripts.mail_dns", run_name="__main__")
    assert caught.value.code == 2


@pytest.mark.parametrize(
    ("given", "full"),
    [
        ("send.updates", "send.updates.example.com"),
        ("resend._domainkey.updates", "resend._domainkey.updates.example.com"),
        ("updates", "updates.example.com"),
        ("send", "send.updates.example.com"),
        ("@", "updates.example.com"),
        ("links.updates.example.com", "links.updates.example.com"),
    ],
)
async def test_record_names_of_a_subdomain_are_not_doubled(given: str, full: str) -> None:
    record = {"type": "CNAME", "name": given, "value": "target.example.net"}
    domain = DOMAIN | {"name": "updates.example.com", "records": [record]}
    _, text = await report(Internet({}, domain))
    assert f"CNAME {full}  target.example.net  [missing]" in text
