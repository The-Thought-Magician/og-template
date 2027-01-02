"""Join tests: a key sees and changes only the names its prefix covers (Route 53), the root of the
authority is made once under a parallel first call, and an Oracle certificate is issued with its
key. Fakes stand in for the session, so nothing here needs a database."""

import asyncio
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from sqlalchemy.dialects import postgresql

from app.cloud.call import Refused
from app.cloud.network import authority, oracle_certs
from app.cloud.network.amazon_common import Ask
from app.cloud.network.amazon_dns import _zones_sorted, create_hosted_zone
from app.cloud.network.amazon_dns_changes import change_info
from app.cloud.network.amazon_dns_names import zone
from app.cloud.network.tables_amazon import NetworkChange, NetworkZone
from app.cloud.network.tables_azure import AzureAuthority

NOW = datetime(2027, 1, 1, tzinfo=UTC)


class FakeResult:
    def __init__(self, rows: list[Any]) -> None:
        self.rows = rows

    def all(self) -> list[Any]:
        return list(self.rows)


class FakeSession:
    """Answers `scalar`, `get` and a select run by `execute` from a queue in order, `scalars` from
    a list, and records the statements it executes."""

    def __init__(self, queue: list[Any] | None = None, rows: list[Any] | None = None) -> None:
        self.queue = list(queue or [])
        self.rows = rows or []
        self.executed: list[Any] = []

    async def scalar(self, query: Any) -> Any:
        return self.queue.pop(0)

    async def get(self, model: Any, key: Any, populate_existing: bool = False) -> Any:
        return self.queue.pop(0)

    async def scalars(self, query: Any) -> FakeResult:
        return FakeResult(self.rows)

    async def execute(self, statement: Any) -> Any:
        self.executed.append(statement)
        if statement.is_select:
            return SimpleNamespace(scalar_one=lambda: self.queue.pop(0))
        return None


def _ask(session: FakeSession, prefix: str | None, params: dict[str, Any] | None = None) -> Ask:
    call = SimpleNamespace(session=session, now=NOW, settings=None)
    caller = SimpleNamespace(network_prefix=prefix)
    return Ask(call, caller, params=params or {})  # type: ignore[arg-type]


def _zone(zone_id: str, name: str) -> NetworkZone:
    return NetworkZone(
        id=zone_id, name=name, caller_reference=zone_id, comment=None, tags={}, created_at=NOW
    )


def test_a_zone_outside_the_prefix_is_not_found_by_id() -> None:
    ask = _ask(FakeSession([_zone("Z1", "other.example.com.")]), prefix="team-")
    with pytest.raises(Refused) as refused:
        _run(zone(ask, "Z1"))
    assert refused.value.code == "NoSuchHostedZone"


def test_a_zone_inside_the_prefix_is_found_by_id() -> None:
    ask = _ask(FakeSession([_zone("Z1", "team-a.example.com.")]), prefix="team-")
    assert _run(zone(ask, "Z1")).id == "Z1"


def test_a_key_without_a_prefix_finds_no_zone() -> None:
    ask = _ask(FakeSession([_zone("Z1", "team-a.example.com.")]), prefix=None)
    with pytest.raises(Refused):
        _run(zone(ask, "Z1"))


def test_the_zone_list_shows_only_the_zones_the_prefix_covers() -> None:
    rows = [_zone("Z1", "team-a.example.com."), _zone("Z2", "other.example.com.")]
    ask = _ask(FakeSession(rows=rows), prefix="team-")
    assert [row.id for row in _run(_zones_sorted(ask))] == ["Z1"]


def test_a_key_cannot_make_a_zone_outside_its_prefix() -> None:
    body = {"Name": "other.example.com", "CallerReference": "r1"}
    ask = _ask(FakeSession(), prefix="team-", params={"CreateHostedZoneRequest": body})
    with pytest.raises(Refused) as refused:
        _run(create_hosted_zone(ask))
    assert refused.value.code == "AccessDenied"


def test_a_change_of_another_zone_is_unknown_to_the_key() -> None:
    change = NetworkChange(id="C1", zone_id="Z2", comment=None, submitted_at=NOW)
    session = FakeSession([change, _zone("Z2", "other.example.com.")])
    with pytest.raises(Refused) as refused:
        _run(change_info(session, SimpleNamespace(network_prefix="team-"), "C1"))  # type: ignore[arg-type]
    assert refused.value.code == "NoSuchChange"


def test_a_change_of_a_zone_in_the_prefix_is_answered() -> None:
    change = NetworkChange(id="C1", zone_id="Z1", comment=None, submitted_at=NOW)
    session = FakeSession([change, _zone("Z1", "team-a.example.com.")])
    info = _run(change_info(session, SimpleNamespace(network_prefix="team-"), "C1"))  # type: ignore[arg-type]
    assert info["Id"] == "/change/C1"


def _run(awaitable: Any) -> Any:
    """Runs one coroutine to its end, with the fakes, which never wait."""
    return asyncio.run(awaitable)


def _root_pair() -> tuple[x509.Certificate, rsa.RSAPrivateKey]:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    return authority._root_cert(key), key


def test_the_root_is_read_again_after_a_parallel_insert() -> None:
    cert, key = _root_pair()
    authority.use_secret("test-secret-of-some-length")
    pem = key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )
    row = AzureAuthority(
        id=authority.ROOT_ID,
        cert_pem=cert.public_bytes(serialization.Encoding.PEM).decode(),
        key_enc=authority._box().encrypt(pem),
    )
    session = FakeSession([None, row])  # no root yet, then the root another call inserted
    got_cert, got_key = _run(authority._root(session))  # type: ignore[arg-type]
    assert got_cert.subject == cert.subject
    assert got_key.public_key().public_numbers() == key.public_key().public_numbers()
    sql = str(session.executed[0].compile(dialect=postgresql.dialect()))
    assert "ON CONFLICT" in sql and "DO NOTHING" in sql


def test_an_issued_certificate_comes_with_its_key() -> None:
    cert, key = _root_pair()
    authority.use_secret("test-secret-of-some-length")

    async def fake_root(session: object) -> tuple[x509.Certificate, rsa.RSAPrivateKey]:
        return cert, key

    original = authority._root
    authority._root = fake_root  # type: ignore[assignment]
    try:
        cert_pem, key_pem, chain_pem = _run(
            authority.issue_keyed(None, ["app.example.test"], 30)  # type: ignore[arg-type]
        )
        plain = _run(authority.issue(None, ["app.example.test"], 30))  # type: ignore[arg-type]
    finally:
        authority._root = original  # type: ignore[assignment]
    leaf = x509.load_pem_x509_certificate(cert_pem.encode())
    leaf_key = serialization.load_pem_private_key(key_pem.encode(), password=None)
    assert leaf.public_key().public_numbers() == leaf_key.public_key().public_numbers()  # type: ignore[union-attr]
    assert chain_pem.startswith("-----BEGIN CERTIFICATE-----")
    assert len(plain) == 2 and plain[1] == chain_pem


def test_oracle_issuing_takes_the_certificate_and_the_key_of_the_authority(
    monkeypatch: Any,
) -> None:
    async def fake_keyed(session: object, names: list[str], days: int) -> tuple[str, str, str]:
        assert names == ["app.example.test"]
        assert days == 30
        return "CERT", "KEY", "CHAIN"

    monkeypatch.setattr(authority, "issue_keyed", fake_keyed)
    monkeypatch.setattr(oracle_certs, "_names", lambda subject, sans: ["app.example.test"])
    monkeypatch.setattr(oracle_certs, "_days", lambda config: 30)
    req = SimpleNamespace(session=None)
    config = {"issuerCertificateAuthorityId": oracle_certs.OUR_AUTHORITY}
    assert _run(oracle_certs._issue(req, "cid", config)) == ("CERT", "KEY")  # type: ignore[arg-type]
