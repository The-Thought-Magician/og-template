"""Delivery to one recipient, with a fake SMTP server in place of the network.

The fake records each connection (host and port), the options of each sent message and each
login, so a test can check what left the server and what never did. The DNS side is the fake
lookup of the mail checks. No socket is opened.
"""

import smtplib
import ssl
from dataclasses import dataclass, field

import pytest

from app.mailserver import delivery
from app.mailserver.delivery import Deferred, Delivered, Failed, mx_hosts
from app.mailserver.mta_sts import Sts
from app.mailserver.resolver import DnsError
from app.mailserver.settings_mail import MailserverSettings
from tests.mailserver.fakes import FakeLookup

RECIPIENT = "ann@example.com"
SENDER = "bob@sender.example"
RAW = b"Subject: hi\r\n\r\nbody\r\n"
ENFORCE = (
    "version: STSv1\nmode: enforce\nmx: mx1.example.com\nmx: *.mail.example.com\nmax_age: 60\n"
)
TESTING = "version: STSv1\nmode: testing\nmx: mx1.example.com\nmax_age: 60\n"
POLICY_ID = {"_mta-sts.example.com": ["v=STSv1; id=1"]}


@dataclass
class Server:
    """How one fake host answers. A field that is set makes that step fail."""

    features: dict[str, str] = field(default_factory=lambda: {"starttls": "", "8bitmime": ""})
    connect_error: Exception | None = None
    starttls_error: Exception | None = None
    send_error: Exception | None = None
    refused: tuple[int, bytes] | None = None
    login_error: Exception | None = None


@dataclass(frozen=True)
class Sent:
    host: str
    tls: bool
    sender: str
    recipients: list[str]
    options: list[str]
    raw: bytes


@dataclass
class Network:
    """The hosts the test can reach. A host that is not listed refuses the connection."""

    servers: dict[str, Server] = field(default_factory=dict)
    connections: list[tuple[str, int]] = field(default_factory=list)
    logins: list[tuple[str, str]] = field(default_factory=list)
    sent: list[Sent] = field(default_factory=list)


class Broken(FakeLookup):
    """A lookup whose MX or TXT query fails, as a DNS server that does not answer does."""

    def __init__(
        self,
        fail: str,
        mx: dict[str, list[tuple[int, str]]] | None = None,
        txt: dict[str, list[str]] | None = None,
    ) -> None:
        super().__init__(txt=txt, mx=mx)
        self.fail = fail

    async def mx(self, name: str) -> list[tuple[int, str]]:
        if self.fail == "mx":
            raise DnsError("no answer")
        return await super().mx(name)

    async def txt(self, name: str) -> list[str]:
        if self.fail == "txt":
            raise DnsError("no answer")
        return await super().txt(name)


def _install(monkeypatch: pytest.MonkeyPatch, network: Network) -> None:
    class FakeSMTP:
        def __init__(self, host: str, port: int, local_hostname: str, timeout: float) -> None:
            self.host = host
            self.server = network.servers.get(
                host, Server(connect_error=ConnectionRefusedError("no such host"))
            )
            network.connections.append((host, port))
            if self.server.connect_error is not None:
                raise self.server.connect_error
            self.esmtp_features = dict(self.server.features)
            self.tls = False

        def __enter__(self) -> "FakeSMTP":
            return self

        def __exit__(self, *exc: object) -> None:
            return None

        def ehlo(self, name: str) -> tuple[int, bytes]:
            return (250, b"ok")

        def has_extn(self, name: str) -> bool:
            return name.lower() in self.esmtp_features

        def starttls(self, context: ssl.SSLContext) -> tuple[int, bytes]:
            if self.server.starttls_error is not None:
                raise self.server.starttls_error
            self.tls = True
            return (220, b"ready")

        def login(self, user: str, password: str) -> tuple[int, bytes]:
            if self.server.login_error is not None:
                raise self.server.login_error
            network.logins.append((user, password))
            return (235, b"ok")

        def sendmail(
            self, sender: str, recipients: list[str], raw: bytes, mail_options: list[str]
        ) -> dict[str, tuple[int, bytes]]:
            if self.server.send_error is not None:
                raise self.server.send_error
            if self.server.refused is not None:
                code, text = self.server.refused
                raise smtplib.SMTPRecipientsRefused({recipients[0]: (code, text)})
            network.sent.append(
                Sent(self.host, self.tls, sender, list(recipients), list(mail_options), raw)
            )
            return {}

    monkeypatch.setattr(delivery.smtplib, "SMTP", FakeSMTP)


def _settings(**changes: object) -> MailserverSettings:
    return MailserverSettings(_env_file=None, hostname="mail.example.com", **changes)  # pyright: ignore[reportCallIssue]


def _sts(lookup: FakeLookup, policy: str) -> Sts:
    """The policy file is served as `policy`. An empty text is not a policy."""

    async def fetch(url: str) -> str:
        return policy

    return Sts(lookup, fetch)


def _mx(*records: tuple[int, str]) -> FakeLookup:
    return FakeLookup(mx={"example.com": list(records)})


async def _deliver(
    network: Network,
    monkeypatch: pytest.MonkeyPatch,
    lookup: FakeLookup,
    policy: str = "",
    **changes: object,
) -> delivery.Outcome:
    """Send RECIPIENT one message. With a policy, the lookup also publishes the MTA-STS id."""
    _install(monkeypatch, network)
    if policy:
        lookup.texts.update(POLICY_ID)
    return await delivery.deliver(
        SENDER, RECIPIENT, RAW, _settings(**changes), lookup, _sts(lookup, policy)
    )


async def test_null_mx_is_read_as_no_mail_server(monkeypatch: pytest.MonkeyPatch) -> None:
    for null in ("", "."):
        lookup = _mx((0, null))
        assert await mx_hosts(lookup, "example.com") is None
    network = Network()
    outcome = await _deliver(network, monkeypatch, _mx((0, ".")))
    assert outcome == Failed("the domain accepts no mail (null MX)")
    assert network.connections == []


async def test_mx_hosts_are_tried_by_preference_and_empty_names_are_dropped() -> None:
    lookup = _mx((20, "backup.example.com"), (10, "mx1.example.com"), (30, ""))
    assert await mx_hosts(lookup, "example.com") == ["mx1.example.com", "backup.example.com"]


async def test_domain_without_mx_is_delivered_to_its_own_address(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    lookup = FakeLookup(addresses={"example.com": ["192.0.2.7"]})
    assert await mx_hosts(lookup, "example.com") == ["example.com"]
    network = Network({"example.com": Server()})
    outcome = await _deliver(network, monkeypatch, lookup)
    assert outcome == Delivered(True, "example.com")
    assert network.connections == [("example.com", 25)]


async def test_domain_with_no_mx_and_no_address_has_no_mail_server(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert await mx_hosts(FakeLookup(), "example.com") == []
    network = Network()
    outcome = await _deliver(network, monkeypatch, FakeLookup())
    assert outcome == Failed("the domain has no mail server")


async def test_mx_delivery_uses_port_25_starttls_and_8bitmime(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    network = Network({"mx1.example.com": Server()})
    outcome = await _deliver(network, monkeypatch, _mx((10, "mx1.example.com")))
    assert outcome == Delivered(True, "mx1.example.com")
    assert network.connections == [("mx1.example.com", 25)]
    [sent] = network.sent
    assert (sent.tls, sent.sender, sent.recipients, sent.raw) == (True, SENDER, [RECIPIENT], RAW)
    assert sent.options == ["BODY=8BITMIME"]


async def test_plain_text_is_sent_when_the_server_has_no_starttls_and_tls_is_optional(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    network = Network({"mx1.example.com": Server(features={})})
    outcome = await _deliver(network, monkeypatch, _mx((10, "mx1.example.com")))
    assert outcome == Delivered(False, "mx1.example.com")
    assert network.sent[0].options == []


async def test_enforce_defers_when_the_mx_offers_no_tls(monkeypatch: pytest.MonkeyPatch) -> None:
    network = Network({"mx1.example.com": Server(features={})})
    outcome = await _deliver(network, monkeypatch, _mx((10, "mx1.example.com")), policy=ENFORCE)
    assert outcome == Deferred("the server offers no TLS, and TLS is required")
    assert network.sent == []


async def test_enforce_skips_mx_hosts_that_the_policy_does_not_list(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    network = Network(
        {"evil.example.net": Server(), "a.mail.example.com": Server(), "mx1.example.com": Server()}
    )
    lookup = _mx((5, "evil.example.net"), (10, "a.mail.example.com"), (20, "mx1.example.com"))
    outcome = await _deliver(network, monkeypatch, lookup, policy=ENFORCE)
    assert outcome == Delivered(True, "a.mail.example.com")
    assert network.connections == [("a.mail.example.com", 25)]


async def test_enforce_with_no_matching_mx_is_deferred_without_a_connection(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    network = Network({"evil.example.net": Server()})
    outcome = await _deliver(network, monkeypatch, _mx((10, "evil.example.net")), policy=ENFORCE)
    assert outcome == Deferred("no MX host matches the MTA-STS policy")
    assert network.connections == []


async def test_testing_mode_still_delivers_in_plain_text(monkeypatch: pytest.MonkeyPatch) -> None:
    network = Network({"mx1.example.com": Server(features={})})
    outcome = await _deliver(network, monkeypatch, _mx((10, "mx1.example.com")), policy=TESTING)
    assert outcome == Delivered(False, "mx1.example.com")


async def test_unreadable_mta_sts_record_defers_and_sends_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    lookup = Broken("txt", mx={"example.com": [(10, "mx1.example.com")]})
    network = Network({"mx1.example.com": Server()})
    outcome = await _deliver(network, monkeypatch, lookup)
    assert isinstance(outcome, Deferred)
    assert outcome.reason.startswith("the MTA-STS record could not be read")
    assert network.connections == []


async def test_unreadable_mx_records_defer(monkeypatch: pytest.MonkeyPatch) -> None:
    lookup = Broken("mx", txt=POLICY_ID)
    network = Network()
    outcome = await _deliver(network, monkeypatch, lookup)
    assert isinstance(outcome, Deferred)
    assert outcome.reason.startswith("the MX records could not be read")


async def test_a_refused_connection_moves_on_to_the_next_mx_host(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    network = Network({"mx2.example.com": Server()})
    lookup = _mx((10, "mx1.example.com"), (20, "mx2.example.com"))
    outcome = await _deliver(network, monkeypatch, lookup)
    assert outcome == Delivered(True, "mx2.example.com")
    assert network.connections == [("mx1.example.com", 25), ("mx2.example.com", 25)]


async def test_when_every_host_defers_the_last_reason_is_reported(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    network = Network({"mx1.example.com": Server(connect_error=TimeoutError("slow"))})
    lookup = _mx((10, "mx1.example.com"), (20, "mx2.example.com"))
    outcome = await _deliver(network, monkeypatch, lookup)
    assert outcome == Deferred("connection failed: ConnectionRefusedError")
    assert len(network.connections) == 2


@pytest.mark.parametrize(
    ("error", "reason"),
    [
        (TimeoutError("slow"), "connection failed: TimeoutError"),
        (smtplib.SMTPServerDisconnected("gone"), "connection failed: SMTPServerDisconnected"),
        (OSError("no route"), "connection failed: OSError"),
    ],
)
async def test_connection_trouble_defers_with_its_name(
    monkeypatch: pytest.MonkeyPatch, error: Exception, reason: str
) -> None:
    network = Network({"mx1.example.com": Server(connect_error=error)})
    outcome = await _deliver(network, monkeypatch, _mx((10, "mx1.example.com")))
    assert outcome == Deferred(reason)


async def test_a_5xx_reply_from_the_first_host_is_final(monkeypatch: pytest.MonkeyPatch) -> None:
    network = Network(
        {"mx1.example.com": Server(send_error=smtplib.SMTPDataError(550, b"no such user"))}
    )
    lookup = _mx((10, "mx1.example.com"), (20, "mx2.example.com"))
    outcome = await _deliver(network, monkeypatch, lookup)
    assert outcome == Failed("550 no such user")
    assert network.connections == [("mx1.example.com", 25)]


async def test_a_4xx_reply_defers_the_message(monkeypatch: pytest.MonkeyPatch) -> None:
    network = Network(
        {"mx1.example.com": Server(send_error=smtplib.SMTPDataError(451, b"try later"))}
    )
    outcome = await _deliver(network, monkeypatch, _mx((10, "mx1.example.com")))
    assert outcome == Deferred("451 try later")


async def test_a_refused_recipient_fails_on_5xx_and_defers_on_4xx(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    hard = Network({"mx1.example.com": Server(refused=(550, b"unknown user"))})
    outcome = await _deliver(hard, monkeypatch, _mx((10, "mx1.example.com")))
    assert outcome == Failed("550 unknown user")

    soft = Network({"mx1.example.com": Server(refused=(450, b"greylisted"))})
    outcome = await _deliver(soft, monkeypatch, _mx((10, "mx1.example.com")))
    assert outcome == Deferred("450 greylisted")


async def test_a_message_over_the_server_size_limit_fails_without_sending(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    network = Network({"mx1.example.com": Server(features={"starttls": "", "size": "10"})})
    outcome = await _deliver(network, monkeypatch, _mx((10, "mx1.example.com")))
    assert outcome == Failed("the message is larger than this server allows")
    assert network.sent == []


@pytest.mark.parametrize("size", ["0", "unlimited"])
async def test_a_size_that_is_zero_or_not_a_number_means_no_limit(
    monkeypatch: pytest.MonkeyPatch, size: str
) -> None:
    network = Network({"mx1.example.com": Server(features={"starttls": "", "size": size})})
    outcome = await _deliver(network, monkeypatch, _mx((10, "mx1.example.com")))
    assert outcome == Delivered(True, "mx1.example.com")


async def test_a_tls_failure_retries_in_plain_text_on_a_new_connection(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    network = Network({"mx1.example.com": Server(starttls_error=ssl.SSLError("bad cert"))})
    outcome = await _deliver(network, monkeypatch, _mx((10, "mx1.example.com")))
    assert outcome == Delivered(False, "mx1.example.com")
    assert network.connections == [("mx1.example.com", 25), ("mx1.example.com", 25)]
    assert [sent.tls for sent in network.sent] == [False]


async def test_a_tls_failure_under_enforce_never_falls_back_to_plain_text(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    network = Network({"mx1.example.com": Server(starttls_error=ssl.SSLError("bad cert"))})
    outcome = await _deliver(network, monkeypatch, _mx((10, "mx1.example.com")), policy=ENFORCE)
    assert outcome == Deferred("TLS failed: SSLError")
    assert network.connections == [("mx1.example.com", 25)]
    assert network.sent == []


async def test_a_plain_text_retry_is_not_made_after_a_non_tls_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    network = Network({"mx1.example.com": Server(connect_error=TimeoutError())})
    await _deliver(network, monkeypatch, _mx((10, "mx1.example.com")))
    assert network.connections == [("mx1.example.com", 25)]


async def test_relay_sends_through_the_smarthost_with_login_after_tls(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    network = Network({"smarthost.example": Server()})
    # The lookup would fail for a null MX, so a relay that asked MX would not deliver.
    lookup = _mx((0, "."))
    outcome = await _deliver(
        network,
        monkeypatch,
        lookup,
        relay_host="smarthost.example",
        relay_port="2587",
        relay_user="relay-user",
        relay_password="relay-pass",
    )
    assert outcome == Delivered(True, "smarthost.example")
    assert network.connections == [("smarthost.example", 2587)]
    assert network.logins == [("relay-user", "relay-pass")]
    assert network.sent[0].tls is True


async def test_relay_without_tls_defers_and_never_sends_the_password(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    network = Network({"smarthost.example": Server(features={})})
    outcome = await _deliver(
        network,
        monkeypatch,
        FakeLookup(),
        relay_host="smarthost.example",
        relay_user="relay-user",
        relay_password="relay-pass",
    )
    assert outcome == Deferred("the server offers no TLS, and TLS is required")
    assert network.logins == []
    assert network.sent == []


async def test_relay_tls_failure_defers_without_a_plain_retry(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    network = Network({"smarthost.example": Server(starttls_error=ssl.SSLError("bad"))})
    outcome = await _deliver(
        network,
        monkeypatch,
        FakeLookup(),
        relay_host="smarthost.example",
        relay_user="relay-user",
        relay_password="relay-pass",
    )
    assert outcome == Deferred("TLS failed: SSLError")
    assert network.connections == [("smarthost.example", 587)]
    assert network.logins == []


async def test_relay_rejected_login_is_a_final_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    network = Network(
        {
            "smarthost.example": Server(
                login_error=smtplib.SMTPAuthenticationError(535, b"bad credentials")
            )
        }
    )
    outcome = await _deliver(
        network,
        monkeypatch,
        FakeLookup(),
        relay_host="smarthost.example",
        relay_user="relay-user",
        relay_password="relay-pass",
    )
    assert outcome == Failed("535 bad credentials")


async def test_relay_without_a_password_sends_without_login(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    network = Network({"smarthost.example": Server()})
    outcome = await _deliver(
        network, monkeypatch, FakeLookup(), relay_host="smarthost.example", relay_user="relay-user"
    )
    assert outcome == Delivered(True, "smarthost.example")
    assert network.logins == []


async def test_a_password_is_never_sent_over_a_connection_without_tls(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # deliver() never asks for this path today; the guard stays, and this test keeps it honest.
    network = Network({"smarthost.example": Server(features={})})
    _install(monkeypatch, network)
    outcome = delivery._attempt(
        "smarthost.example",
        587,
        SENDER,
        RECIPIENT,
        RAW,
        helo="mail.example.com",
        use_tls=False,
        require_tls=False,
        auth=("relay-user", "relay-pass"),
    )
    assert outcome == Failed("the smarthost would get a password without TLS")
    assert network.logins == []
