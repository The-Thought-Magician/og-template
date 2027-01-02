"""Azure Queue Storage: the account, queue and message calls, with their refusals. Calls go through
the server's ASGI app, with no background loop, and are signed the way the official client signs
them. No cloud is called: the keys are made here."""

import base64
import hashlib
import hmac
import xml.etree.ElementTree as ET
from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from email.utils import format_datetime
from urllib.parse import urlencode
from uuid import UUID, uuid4

import httpx
import pytest
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app import config
from app.cloud.call import Refused
from app.cloud.server import create_app
from app.cloud.topics import azure_queues, storage_auth
from app.cloud.topics.azure_params import METADATA_LIMIT, check_name, may, number
from app.cloud.topics.azure_xml import parse
from app.models import CloudFeedMessage
from tests.reset import empty_tables

ACCOUNT = "devacct"
XML = '<?xml version="1.0" encoding="utf-8"?>'


@dataclass
class Azure:
    """A client with one storage account's key. `sessions` reaches the database for set-up."""

    http: httpx.AsyncClient
    account: str
    key: str
    sessions: async_sessionmaker[AsyncSession]

    async def send(
        self,
        method: str,
        path: str,
        query: str = "",
        *,
        body: bytes = b"",
        headers: dict[str, str] | None = None,
        version: bool = True,
    ) -> httpx.Response:
        """A Shared Key call. The signature covers the headers as Azure's string to sign does."""
        url = f"/{self.account}{path}"
        sent: dict[str, str] = {"x-ms-date": format_datetime(datetime.now(UTC), usegmt=True)}
        if version:
            sent["x-ms-version"] = "2026-10-06"
        sent |= headers or {}
        if body:
            sent["content-type"] = "application/xml"
        signing = {name.lower(): value for name, value in sent.items()}
        if body:
            signing["content-length"] = str(len(body))
        text_ = storage_auth.string_to_sign(method, url, query, signing, self.account)
        mac = hmac.new(base64.b64decode(self.key), text_.encode(), hashlib.sha256).digest()
        sent["authorization"] = f"SharedKey {self.account}:{base64.b64encode(mac).decode()}"
        target = f"{url}?{query}" if query else url
        return await self.http.request(method, target, content=body or None, headers=sent)

    async def sas(
        self, method: str, path: str, permissions: str, body: bytes = b"", **changes: str
    ) -> httpx.Response:
        """A call with a Shared Access Signature in the query, signed with the account key."""
        expiry = datetime.now(UTC) + timedelta(hours=1)
        fields = {
            "sp": permissions,
            "se": expiry.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "sv": "2026-10-06",
        }
        fields |= changes
        queue = path.split("/")[1]
        text_ = "\n".join(
            [
                fields.get("sp", ""),
                fields.get("st", ""),
                fields.get("se", ""),
                f"/queue/{self.account}/{queue}",
                fields.get("si", ""),
                "",
                "",
                fields["sv"],
            ]
        )
        mac = hmac.new(base64.b64decode(self.key), text_.encode(), hashlib.sha256).digest()
        query = urlencode(fields | {"sig": base64.b64encode(mac).decode()})
        return await self.http.request(
            method,
            f"/{self.account}{path}?{query}",
            content=body or None,
            headers={"x-ms-version": "2026-10-06"},
        )

    async def make(self, name: str, metadata: dict[str, str] | None = None) -> httpx.Response:
        headers = {f"x-ms-meta-{k}": v for k, v in (metadata or {}).items()}
        return await self.send("PUT", f"/{name}", headers=headers)

    async def enqueue(self, name: str, text_: str, query: str = "") -> ET.Element:
        """Adds one message and returns its QueueMessage element, with its receipt."""
        body = f"{XML}<QueueMessage><MessageText>{text_}</MessageText></QueueMessage>"
        sent = await self.send("POST", f"/{name}/messages", query, body=body.encode())
        assert sent.status_code == 201, sent.text
        found = ET.fromstring(sent.text).find("QueueMessage")
        assert found is not None
        return found

    async def dequeue(self, name: str, query: str = "") -> list[ET.Element]:
        sent = await self.send("GET", f"/{name}/messages", query)
        assert sent.status_code == 200, sent.text
        return list(ET.fromstring(sent.text))


@dataclass
class Keys:
    """The queue client of ACCOUNT, which may use queues with the prefix app-, and the client of
    a second account whose key may use no queue at all."""

    app: Azure
    none: Azure


@pytest.fixture
async def keys(tables: None, cloud_settings: config.Settings) -> AsyncIterator[Keys]:
    app = create_app(cloud_settings)
    async with app.state.sessions.begin() as session:
        await empty_tables(session)
        key = await storage_auth.make_key(session, cloud_settings, ACCOUNT, "app-")
        nothing = await storage_auth.make_key(session, cloud_settings, "noqueue", None)
    transport = httpx.ASGITransport(app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as http:
        sessions = app.state.sessions
        yield Keys(Azure(http, ACCOUNT, key, sessions), Azure(http, "noqueue", nothing, sessions))


def code(response: httpx.Response) -> str:
    found = ET.fromstring(response.text).findtext("Code")
    assert found is not None
    return found


def names_of(root: ET.Element) -> list[str]:
    return [node.text or "" for node in root.iter("Name")]


# Sign-in, routing and the version header -------------------------------------------------------


async def test_a_call_needs_the_version_header(keys: Keys) -> None:
    sent = await keys.app.send("PUT", "/app-one", version=False)
    assert sent.status_code == 400
    assert code(sent) == "MissingRequiredHeader"


async def test_a_bad_timeout_is_refused(keys: Keys) -> None:
    sent = await keys.app.send("GET", "/app-one", "timeout=-1")
    assert code(sent) == "OutOfRangeQueryParameterValue"
    assert (
        code(await keys.app.send("GET", "/app-one", "timeout=soon")) == "InvalidQueryParameterValue"
    )


async def test_a_path_that_names_no_operation_is_refused(keys: Keys) -> None:
    assert code(await keys.app.send("GET", "/app-one/other")) == "InvalidUri"
    assert code(await keys.app.send("GET", "/app-one/messages/m/extra")) == "InvalidUri"


async def test_an_account_call_needs_a_known_service_operation(keys: Keys) -> None:
    assert code(await keys.app.send("GET", "/", "restype=container")) == "InvalidUri"
    bogus = await keys.app.send("PUT", "/", "restype=service&comp=bogus")
    assert code(bogus) == "UnsupportedHttpVerb"
    delegation = await keys.app.send("POST", "/", "restype=service&comp=userdelegationkey")
    assert delegation.status_code == 403
    assert code(delegation) == "AuthenticationFailed"


async def test_a_sas_call_is_allowed_for_its_permissions_only(keys: Keys) -> None:
    await keys.app.make("app-sas")
    body = f"{XML}<QueueMessage><MessageText>sas</MessageText></QueueMessage>".encode()
    assert (await keys.app.sas("POST", "/app-sas/messages", "a", body)).status_code == 201
    refused = await keys.app.sas("DELETE", "/app-sas/messages", "a")
    assert refused.status_code == 403
    later = (datetime.now(UTC) + timedelta(hours=2)).strftime("%Y-%m-%dT%H:%M:%SZ")
    assert (await keys.app.sas("POST", "/app-sas/messages", "a", body, st=later)).status_code == 403
    assert (
        await keys.app.sas("POST", "/app-sas/messages", "a", body, si="policy")
    ).status_code == 403
    ip = "10.0.0.1"
    assert (await keys.app.sas("POST", "/app-sas/messages", "a", body, sip=ip)).status_code == 403


# Queues ----------------------------------------------------------------------------------------


async def test_a_queue_is_made_once_and_the_same_metadata_is_no_change(keys: Keys) -> None:
    assert (await keys.app.make("app-one", {"team": "a"})).status_code == 201
    assert (await keys.app.make("app-one", {"team": "a"})).status_code == 204
    conflict = await keys.app.make("app-one", {"team": "b"})
    assert conflict.status_code == 409
    assert code(conflict) == "QueueAlreadyExists"


async def test_a_queue_name_must_be_in_the_allowed_form(keys: Keys) -> None:
    for name in ("ap", "app--one", "app-one-", "App-one", "a" * 64):
        sent = await keys.app.make(name)
        assert sent.status_code == 400
        assert code(sent) == "OutOfRangeInput"


def test_the_name_and_number_checks_refuse_what_azure_refuses() -> None:
    assert check_name("app-one") == "app-one"
    with pytest.raises(Refused):
        check_name("x-")
    assert number({}, "numofmessages", 1, 32, 1) == 1
    with pytest.raises(Refused):
        number({"numofmessages": "33"}, "numofmessages", 1, 32, 1)


async def test_a_key_sees_only_its_own_queues(keys: Keys) -> None:
    sent = await keys.app.make("other-queue")
    assert sent.status_code == 403
    assert code(sent) == "AuthorizationPermissionMismatch"
    refused = await keys.none.send("GET", "/app-one", "comp=metadata")
    assert code(refused) == "AuthorizationPermissionMismatch"


def test_a_key_with_no_prefix_may_use_no_queue() -> None:
    with pytest.raises(Refused):
        may(None, "app-one")
    may("", "app-one")


def test_metadata_names_and_values_are_checked() -> None:
    kept = azure_queues.metadata_in({"x-ms-meta": "ignored", "x-ms-meta-team": "a"})
    assert kept == [["team", "a"]]
    bad_names = (
        {"x-ms-meta-1bad": "a"},
        {"x-ms-meta-": "a"},
        {"x-ms-meta-Team": "a", "x-ms-meta-team": "b"},
    )
    for headers in bad_names:
        with pytest.raises(Refused) as refused:
            azure_queues.metadata_in(headers)
        assert refused.value.code == "InvalidMetadata"
    with pytest.raises(Refused):
        azure_queues.metadata_in({"x-ms-meta-team": "a\x01"})
    with pytest.raises(Refused):
        azure_queues.metadata_in({"x-ms-meta-team": "\u20ac"})
    assert azure_queues.metadata_in({"x-ms-meta-team": "caf\u00e9"}) == [["team", "caf\u00e9"]]
    with pytest.raises(Refused) as big:
        azure_queues.metadata_in({"x-ms-meta-team": "x" * METADATA_LIMIT})
    assert big.value.code == "MetadataTooLarge"


async def test_properties_count_the_messages_and_show_the_metadata(keys: Keys) -> None:
    await keys.app.make("app-one", {"team": "a"})
    await keys.app.enqueue("app-one", "one")
    shown = await keys.app.send("GET", "/app-one", "comp=metadata")
    assert shown.status_code == 200
    assert shown.headers["x-ms-approximate-messages-count"] == "1"
    assert shown.headers["x-ms-meta-team"] == "a"


async def test_set_metadata_replaces_it(keys: Keys) -> None:
    await keys.app.make("app-one", {"team": "a"})
    sent = await keys.app.send("PUT", "/app-one", "comp=metadata", headers={"x-ms-meta-team": "b"})
    assert sent.status_code == 204
    shown = await keys.app.send("GET", "/app-one", "comp=metadata")
    assert shown.headers["x-ms-meta-team"] == "b"


async def test_a_queue_is_deleted_with_its_messages(keys: Keys) -> None:
    await keys.app.make("app-one")
    await keys.app.enqueue("app-one", "gone")
    assert (await keys.app.send("DELETE", "/app-one")).status_code == 204
    missing = await keys.app.send("GET", "/app-one", "comp=metadata")
    assert missing.status_code == 404
    assert code(missing) == "QueueNotFound"
    assert code(await keys.app.send("DELETE", "/app-one")) == "QueueNotFound"


async def test_an_unknown_queue_operation_is_refused(keys: Keys) -> None:
    await keys.app.make("app-one")
    assert code(await keys.app.send("PUT", "/app-one", "comp=weird")) == "UnsupportedHttpVerb"


async def test_the_access_policy_is_stored_and_read_back(keys: Keys) -> None:
    await keys.app.make("app-one")
    empty = await keys.app.send("GET", "/app-one", "comp=acl")
    assert empty.text.endswith("<SignedIdentifiers></SignedIdentifiers>")
    body = (
        f"{XML}<SignedIdentifiers><SignedIdentifier><Id>reader</Id><AccessPolicy>"
        "<Start>2027-01-01T00:00:00Z</Start><Expiry>2027-02-01T00:00:00Z</Expiry>"
        "<Permission>raup</Permission></AccessPolicy></SignedIdentifier></SignedIdentifiers>"
    )
    sent = await keys.app.send("PUT", "/app-one", "comp=acl", body=body.encode())
    assert sent.status_code == 204
    assert "<Id>reader</Id>" in (await keys.app.send("GET", "/app-one", "comp=acl")).text
    assert (await keys.app.send("PUT", "/app-one", "comp=acl")).status_code == 204
    assert code(await keys.app.send("DELETE", "/app-one", "comp=acl")) == "UnsupportedHttpVerb"


async def test_a_bad_access_policy_is_refused(keys: Keys) -> None:
    await keys.app.make("app-one")

    def policy(identifier: str = "r", start: str = "2027-01-01", permission: str = "r") -> bytes:
        return (
            f"{XML}<SignedIdentifiers><SignedIdentifier><Id>{identifier}</Id><AccessPolicy>"
            f"<Start>{start}</Start><Expiry>2027-02-01</Expiry>"
            f"<Permission>{permission}</Permission></AccessPolicy></SignedIdentifier>"
            "</SignedIdentifiers>"
        ).encode()

    cases = (
        (policy(permission="rx"), "InvalidXmlNodeValue"),
        (policy(start="soon"), "InvalidXmlNodeValue"),
        (policy(identifier="i" * 65), "InvalidXmlNodeValue"),
        (
            b"<SignedIdentifiers><SignedIdentifier><Id>x</Id></SignedIdentifier></SignedIdentifiers>",
            "MissingRequiredXmlNode",
        ),
        (b"<Other/>", "InvalidXmlDocument"),
    )
    for body, expected in cases:
        assert code(await keys.app.send("PUT", "/app-one", "comp=acl", body=body)) == expected


# Messages --------------------------------------------------------------------------------------


async def test_a_message_goes_out_once_then_is_hidden_for_its_lease(keys: Keys) -> None:
    await keys.app.make("app-one")
    added = await keys.app.enqueue("app-one", "hello &amp; bye")
    assert added.findtext("PopReceipt")
    (taken,) = await keys.app.dequeue("app-one")
    assert taken.findtext("MessageText") == "hello & bye"
    assert taken.findtext("DequeueCount") == "1"
    assert await keys.app.dequeue("app-one") == []


async def test_two_readers_never_get_the_same_message(keys: Keys) -> None:
    await keys.app.make("app-one")
    await keys.app.enqueue("app-one", "first")
    await keys.app.enqueue("app-one", "second")
    first = await keys.app.dequeue("app-one", "numofmessages=1")
    second = await keys.app.dequeue("app-one", "numofmessages=1")
    assert [m.findtext("MessageText") for m in first + second] == ["first", "second"]


async def test_peek_shows_messages_without_hiding_or_counting_them(keys: Keys) -> None:
    await keys.app.make("app-one")
    await keys.app.enqueue("app-one", "look")
    peeked = await keys.app.send("GET", "/app-one/messages", "peekonly=true&numofmessages=5")
    items = list(ET.fromstring(peeked.text))
    assert [m.findtext("MessageText") for m in items] == ["look"]
    assert items[0].find("PopReceipt") is None
    assert items[0].findtext("DequeueCount") == "0"
    (taken,) = await keys.app.dequeue("app-one")
    assert taken.findtext("DequeueCount") == "1"


async def test_enqueue_limits_are_checked(keys: Keys) -> None:
    await keys.app.make("app-one")
    no_body = await keys.app.send("POST", "/app-one/messages", "visibilitytimeout=9")
    assert code(no_body) == "MissingRequiredXmlNode"
    slow = f"{XML}<QueueMessage><MessageText>x</MessageText></QueueMessage>"
    for query in ("visibilitytimeout=60&messagettl=30", "messagettl=0", "messagettl=2147483648"):
        sent = await keys.app.send("POST", "/app-one/messages", query, body=slow.encode())
        assert code(sent) == "OutOfRangeQueryParameterValue"
    long_text = "x" * (64 * 1024 + 1)
    big = f"<QueueMessage><MessageText>{long_text}</MessageText></QueueMessage>"
    assert (
        code(await keys.app.send("POST", "/app-one/messages", body=big.encode()))
        == "MessageTooLarge"
    )
    gone = await keys.app.send("POST", "/app-none/messages", body=slow.encode())
    assert code(gone) == "QueueNotFound"


async def test_enqueue_body_must_be_the_message_document(keys: Keys) -> None:
    await keys.app.make("app-one")
    cases = {
        b"<QueueMessage><Other/></QueueMessage>": "MissingRequiredXmlNode",
        b"<!DOCTYPE QueueMessage><QueueMessage/>": "InvalidXmlDocument",
        b"<QueueMessage>": "InvalidXmlDocument",
        b"<Other><MessageText>x</MessageText></Other>": "InvalidXmlDocument",
        b"<QueueMessage><MessageText>&x;</MessageText></QueueMessage>": "InvalidXmlDocument",
    }
    for body, expected in cases.items():
        assert code(await keys.app.send("POST", "/app-one/messages", body=body)) == expected
    deep = "<a>" * 20 + "</a>" * 20
    nested = f"<QueueMessage><MessageText>x</MessageText>{deep}</QueueMessage>"
    sent = await keys.app.send("POST", "/app-one/messages", body=nested.encode())
    assert code(sent) == "InvalidXmlDocument"


async def test_dequeue_counts_are_checked(keys: Keys) -> None:
    await keys.app.make("app-one")
    cases = (
        ("numofmessages=0", "OutOfRangeQueryParameterValue"),
        ("numofmessages=33", "OutOfRangeQueryParameterValue"),
        ("numofmessages=many", "InvalidQueryParameterValue"),
        ("visibilitytimeout=0", "OutOfRangeQueryParameterValue"),
    )
    for query, expected in cases:
        assert code(await keys.app.send("GET", "/app-one/messages", query)) == expected


async def test_an_update_gives_a_new_receipt_and_the_old_one_stops(keys: Keys) -> None:
    await keys.app.make("app-one")
    added = await keys.app.enqueue("app-one", "old")
    message_id, receipt = added.findtext("MessageId") or "", added.findtext("PopReceipt") or ""
    body = f"{XML}<QueueMessage><MessageText>new</MessageText></QueueMessage>"
    path = f"/app-one/messages/{message_id}"
    changed = await keys.app.send(
        "PUT", path, f"popreceipt={receipt}&visibilitytimeout=0", body=body.encode()
    )
    assert changed.status_code == 204
    assert changed.headers["x-ms-popreceipt"] != receipt
    assert "x-ms-time-next-visible" in changed.headers
    stale = await keys.app.send("PUT", path, f"popreceipt={receipt}&visibilitytimeout=0")
    assert code(stale) == "PopReceiptMismatch"
    (taken,) = await keys.app.dequeue("app-one")
    assert taken.findtext("MessageText") == "new"


async def test_an_update_without_a_text_keeps_it(keys: Keys) -> None:
    await keys.app.make("app-one")
    added = await keys.app.enqueue("app-one", "kept")
    path = f"/app-one/messages/{added.findtext('MessageId')}"
    query = f"popreceipt={added.findtext('PopReceipt')}&visibilitytimeout=0"
    assert (await keys.app.send("PUT", path, query)).status_code == 204
    (taken,) = await keys.app.dequeue("app-one")
    assert taken.findtext("MessageText") == "kept"


async def test_an_update_or_delete_needs_the_right_message_and_receipt(keys: Keys) -> None:
    await keys.app.make("app-one")
    added = await keys.app.enqueue("app-one", "mine")
    message_id, receipt = added.findtext("MessageId") or "", added.findtext("PopReceipt") or ""
    path = f"/app-one/messages/{message_id}"
    no_receipt = await keys.app.send("PUT", path, "visibilitytimeout=0")
    assert code(no_receipt) == "MissingRequiredQueryParameter"
    no_lease = await keys.app.send("PUT", path, f"popreceipt={receipt}")
    assert code(no_lease) == "MissingRequiredQueryParameter"
    unknown = f"/app-one/messages/{uuid4()}"
    assert (
        code(await keys.app.send("DELETE", unknown, f"popreceipt={receipt}")) == "MessageNotFound"
    )
    not_id = await keys.app.send("DELETE", "/app-one/messages/not-a-uuid", "popreceipt=x")
    assert code(not_id) == "MessageNotFound"
    bad_receipt = await keys.app.send("DELETE", path, "popreceipt=not-a-uuid")
    assert code(bad_receipt) == "PopReceiptMismatch"
    wrong = await keys.app.send("DELETE", path, f"popreceipt={uuid4()}")
    assert code(wrong) == "PopReceiptMismatch"
    assert (await keys.app.send("DELETE", path, f"popreceipt={receipt}")).status_code == 204
    again = await keys.app.send("DELETE", path, f"popreceipt={receipt}")
    assert code(again) == "MessageNotFound"


async def test_a_receipt_from_an_old_taking_no_longer_works(keys: Keys) -> None:
    await keys.app.make("app-one")
    added = await keys.app.enqueue("app-one", "again")
    message_id = added.findtext("MessageId") or ""
    (first,) = await keys.app.dequeue("app-one", "visibilitytimeout=30")
    async with keys.app.sessions.begin() as session:
        await session.execute(
            update(CloudFeedMessage)
            .where(CloudFeedMessage.message_id == UUID(message_id))
            .values(visible_at=datetime.now(UTC) - timedelta(seconds=1))
        )
    (second,) = await keys.app.dequeue("app-one", "visibilitytimeout=30")
    path = f"/app-one/messages/{message_id}"
    old = await keys.app.send("DELETE", path, f"popreceipt={first.findtext('PopReceipt')}")
    assert code(old) == "PopReceiptMismatch"
    current = second.findtext("PopReceipt") or ""
    assert (await keys.app.send("DELETE", path, f"popreceipt={current}")).status_code == 204


async def test_an_expired_message_is_not_taken_and_not_found(keys: Keys) -> None:
    await keys.app.make("app-one")
    added = await keys.app.enqueue("app-one", "short", "messagettl=60")
    message_id = added.findtext("MessageId") or ""
    async with keys.app.sessions.begin() as session:
        await session.execute(
            update(CloudFeedMessage)
            .where(CloudFeedMessage.message_id == UUID(message_id))
            .values(expires_at=datetime.now(UTC) - timedelta(seconds=1))
        )
    assert await keys.app.dequeue("app-one") == []
    path = f"/app-one/messages/{message_id}"
    gone = await keys.app.send("DELETE", path, f"popreceipt={added.findtext('PopReceipt')}")
    assert code(gone) == "MessageNotFound"


async def test_clear_removes_every_message(keys: Keys) -> None:
    await keys.app.make("app-one")
    await keys.app.enqueue("app-one", "a")
    await keys.app.enqueue("app-one", "b")
    assert (await keys.app.send("DELETE", "/app-one/messages")).status_code == 204
    peeked = await keys.app.send("GET", "/app-one/messages", "peekonly=true")
    assert "MessageText" not in peeked.text


async def test_a_message_call_with_another_verb_is_refused(keys: Keys) -> None:
    await keys.app.make("app-one")
    await keys.app.enqueue("app-one", "x")
    assert code(await keys.app.send("PATCH", "/app-one/messages")) == "UnsupportedHttpVerb"
    assert code(await keys.app.send("GET", "/app-one/messages/m-1")) == "UnsupportedHttpVerb"


# Service and account ---------------------------------------------------------------------------


async def test_service_properties_are_kept_and_read_back(keys: Keys) -> None:
    query = "restype=service&comp=properties"
    default = await keys.app.send("GET", "/", query)
    assert default.status_code == 200
    assert "<HourMetrics>" in default.text
    body = f"{XML}<StorageServiceProperties><Cors/></StorageServiceProperties>"
    sent = await keys.app.send("PUT", "/", query, body=body.encode())
    assert sent.status_code == 202
    kept = await keys.app.send("GET", "/", query)
    assert kept.text.endswith("<StorageServiceProperties><Cors /></StorageServiceProperties>")


async def test_bad_service_properties_are_refused(keys: Keys) -> None:
    query = "restype=service&comp=properties"
    assert code(await keys.app.send("PUT", "/", query)) == "MissingRequiredXmlNode"
    other = await keys.app.send("PUT", "/", query, body=b"<Other/>")
    assert code(other) == "InvalidXmlDocument"
    padded = f"<StorageServiceProperties>{' ' * (64 * 1024 + 1)}</StorageServiceProperties>"
    sent = await keys.app.send("PUT", "/", query, body=padded.encode())
    assert code(sent) == "RequestBodyTooLarge"


async def test_statistics_say_the_copy_is_unavailable(keys: Keys) -> None:
    sent = await keys.app.send("GET", "/", "restype=service&comp=stats")
    assert sent.status_code == 200
    assert "<Status>unavailable</Status>" in sent.text


async def test_the_queue_list_pages_and_shows_only_the_keys_queues(keys: Keys) -> None:
    for name in ("app-a", "app-b", "app-c"):
        await keys.app.make(name, {"team": "x"})
    shown = await keys.app.send("GET", "/", "comp=list&maxresults=2&include=metadata")
    first = ET.fromstring(shown.text)
    assert names_of(first) == ["app-a", "app-b"]
    assert first.findtext("NextMarker") == "app-b"
    assert first.find("Queues/Queue/Metadata/team") is not None
    assert (first.get("ServiceEndpoint") or "").endswith(f"/{ACCOUNT}/")
    second = ET.fromstring((await keys.app.send("GET", "/", "comp=list&marker=app-b")).text)
    assert names_of(second) == ["app-c"]
    assert second.findtext("NextMarker") == ""
    filtered = ET.fromstring((await keys.app.send("GET", "/", "comp=list&prefix=app-a")).text)
    assert names_of(filtered) == ["app-a"]
    assert filtered.find("Queues/Queue/Metadata") is None


async def test_the_queue_list_refuses_bad_values(keys: Keys) -> None:
    deleted = await keys.app.send("GET", "/", "comp=list&include=deleted")
    assert code(deleted) == "InvalidQueryParameterValue"
    assert code(await keys.app.send("GET", "/", "comp=list&marker=BAD")) == "InvalidMarker"
    zero = await keys.app.send("GET", "/", "comp=list&maxresults=0")
    assert code(zero) == "OutOfRangeQueryParameterValue"
    assert (
        code(await keys.app.send("GET", "/", "comp=list&prefix=%00"))
        == "InvalidQueryParameterValue"
    )


async def test_a_key_with_no_prefix_lists_no_queues(keys: Keys) -> None:
    listed = await keys.none.send("GET", "/", "comp=list")
    assert names_of(ET.fromstring(listed.text)) == []


def test_the_xml_reader_refuses_what_it_should() -> None:
    assert parse(b"", "QueueMessage") is None
    with pytest.raises(Refused):
        parse(b"<!ENTITY x 'y'><QueueMessage/>", "QueueMessage")
    with pytest.raises(Refused):
        parse(b"<QueueMessage", "QueueMessage")


def test_a_signature_with_a_non_ascii_character_is_refused_as_a_refusal() -> None:
    with pytest.raises(Refused) as caught:
        storage_auth._verify(b"k" * 64, "text", "\u00e9")
    assert caught.value.code == "AuthenticationFailed"


def test_the_date_line_is_empty_when_x_ms_date_is_sent() -> None:
    plain = {"date": "Mon, 01 Jan 2027 00:00:00 GMT", "x-ms-date": "Mon, 01 Jan 2027 00:00:00 GMT"}
    text = storage_auth.string_to_sign("GET", "/acct/q", "", plain, "acct")
    assert text.split("\n")[6] == ""
    bare = {"date": "Mon, 01 Jan 2027 00:00:00 GMT"}
    kept = storage_auth.string_to_sign("GET", "/acct/q", "", bare, "acct")
    assert kept.split("\n")[6] == "Mon, 01 Jan 2027 00:00:00 GMT"
