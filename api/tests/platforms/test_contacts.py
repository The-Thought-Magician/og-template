"""The common test every customer system passes. Each one has a sample in samples/contacts/."""

from datetime import datetime
from typing import Any

import httpx
import pytest
from samples import (
    FAULTS,
    Network,
    Script,
    assert_nothing_private,
    assert_request_matches,
    load_sample,
    platform,
    platform_names,
    private_settings,
    sample_names,
    use_settings,
)

from app.platforms import PlatformError
from app.platforms.contacts import Contact, Contacts, Notes

FEATURE = "contacts"
CONTACT = Contact("reader@example.com", "Test", "Reader")
NOTE = "Test note"
PRIVATE = [CONTACT.email, CONTACT.last_name, NOTE]
NAMES = platform_names(FEATURE)
WITH_NOTES = [name for name in NAMES if load_sample(FEATURE, name)["note"]]


def contacts(name: str, http: httpx.AsyncClient) -> Contacts:
    return platform(FEATURE, name).connect(http)


def noting(found: Contacts) -> Notes:
    assert isinstance(found, Notes)
    return found


def check(requests: list[httpx.Request], calls: list[dict[str, Any]]) -> None:
    assert len(requests) == len(calls)
    for request, call in zip(requests, calls, strict=True):
        # Personal data stays out of addresses, which end up in logs.
        assert "reader" not in str(request.url)
        documented = call["request"]
        body = documented["body"]
        if isinstance(body, dict) and body.get("properties", {}).get("hs_timestamp") == "NOW":
            sent = request.content.decode()
            stamp = sent.split('"hs_timestamp":"')[1].split('"')[0]
            assert datetime.fromisoformat(stamp).tzinfo
            documented = documented | {
                "body": body | {"properties": body["properties"] | {"hs_timestamp": stamp}}
            }
        assert_request_matches(request, documented)


def test_every_platform_has_a_sample_and_every_sample_a_platform() -> None:
    assert sample_names(FEATURE) == NAMES


@pytest.mark.parametrize("name", NAMES)
async def test_save_sends_the_documented_requests_and_gives_the_id(
    name: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    sample = load_sample(FEATURE, name)
    use_settings(monkeypatch, sample)
    network = Script(sample["save"], None, [])
    async with network.client() as http:
        assert await contacts(name, http).save(CONTACT) == sample["id"]
    check(network.requests, sample["save"])


@pytest.mark.parametrize("name", WITH_NOTES)
async def test_add_note_sends_the_documented_requests(
    name: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    sample = load_sample(FEATURE, name)
    use_settings(monkeypatch, sample)
    network = Script(sample["note"], None, [])
    async with network.client() as http:
        await noting(contacts(name, http)).add_note(sample["id"], NOTE)
    check(network.requests, sample["note"])


@pytest.mark.parametrize("name", [name for name in NAMES if name not in WITH_NOTES])
async def test_a_platform_without_notes_says_so(name: str, monkeypatch: pytest.MonkeyPatch) -> None:
    use_settings(monkeypatch, load_sample(FEATURE, name))
    async with httpx.AsyncClient() as http:
        assert not isinstance(contacts(name, http), Notes)


async def run(name: str, operation: str, network: Network) -> None:
    sample = load_sample(FEATURE, name)
    async with network.client() as http:
        if operation == "save":
            await contacts(name, http).save(CONTACT)
        else:
            await noting(contacts(name, http)).add_note(sample["id"], NOTE)


OPERATIONS = [(name, "save") for name in NAMES] + [(name, "note") for name in WITH_NOTES]


@pytest.mark.parametrize("fault", [*FAULTS, "unreadable"])
@pytest.mark.parametrize(("name", "operation"), OPERATIONS)
async def test_failure_is_a_platform_error_with_nothing_private(
    name: str,
    operation: str,
    fault: str,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    sample = load_sample(FEATURE, name)
    use_settings(monkeypatch, sample)
    private = [*private_settings(sample), *PRIVATE]
    calls = sample[operation]
    # An answer that no one reads, such as a note's, may be anything.
    if fault == "unreadable" and operation == "note" and name != "zoho_crm":
        return
    network = Script(calls, fault, private)
    with pytest.raises(PlatformError) as caught:
        await run(name, operation, network)
    assert caught.value.platform == platform(FEATURE, name).PLATFORM.name
    assert_nothing_private(caught.value, private, caplog.text)


@pytest.mark.parametrize(
    "name", [name for name in NAMES if "refused_inside" in load_sample(FEATURE, name)]
)
async def test_a_refusal_inside_a_good_answer_is_an_error(
    name: str, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    sample = load_sample(FEATURE, name)
    use_settings(monkeypatch, sample)
    refused = sample["refused_inside"]
    calls = [*sample["save"][:-1], {"response": refused}]
    with pytest.raises(PlatformError) as caught:
        await run(name, "save", Script(calls, None, []))
    assert caught.value.code == refused.get("code")
    assert_nothing_private(caught.value, PRIVATE, caplog.text)


async def test_copper_updates_the_person_it_finds(monkeypatch: pytest.MonkeyPatch) -> None:
    sample = load_sample(FEATURE, "copper")
    use_settings(monkeypatch, sample)
    network = Script(sample["update"], None, [])
    async with network.client() as http:
        assert await contacts("copper", http).save(CONTACT) == sample["id"]
    check(network.requests, sample["update"])


async def test_copper_found_by_email_alone_is_not_changed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sample = load_sample(FEATURE, "copper")
    use_settings(monkeypatch, sample)
    network = Script(sample["update"][:1], None, [])
    async with network.client() as http:
        assert await contacts("copper", http).save(Contact(CONTACT.email)) == sample["id"]
    assert len(network.requests) == 1


async def test_copper_refuses_a_search_answer_of_another_shape(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    use_settings(monkeypatch, load_sample(FEATURE, "copper"))
    calls = [{"response": {"status": 200, "body": {"people": []}}}]
    async with Script(calls, None, []).client() as http:
        with pytest.raises(PlatformError) as caught:
            await contacts("copper", http).save(CONTACT)
    assert caught.value.code == "unexpected_answer"


@pytest.mark.parametrize("name", NAMES)
async def test_an_unknown_name_is_left_as_it_is(name: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """A contact saved by email alone must not have its name wiped."""
    sample = load_sample(FEATURE, name)
    use_settings(monkeypatch, sample)
    network = Script(sample["save"], None, [])
    async with network.client() as http:
        await contacts(name, http).save(Contact(CONTACT.email))
    for request in network.requests:
        sent = request.content.decode()
        assert '""' not in sent
        assert "null" not in sent
        assert CONTACT.first_name + " " not in sent


@pytest.mark.parametrize("setting", ["ACTIVECAMPAIGN_URL", "FRESHSALES_URL", "ZOHO_CRM_URL"])
async def test_an_address_from_a_setting_must_be_https(
    setting: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    name = setting.removesuffix("_URL").lower()
    use_settings(monkeypatch, load_sample(FEATURE, name))
    monkeypatch.setenv(setting, "http://crm.example.com")
    async with httpx.AsyncClient() as http:
        with pytest.raises(ValueError, match="must use https"):
            contacts(name, http)


async def test_an_id_from_elsewhere_cannot_change_the_address(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for name in ("zoho_crm", "activecampaign"):
        sample = load_sample(FEATURE, name)
        use_settings(monkeypatch, sample)
        network = Script(sample["note"], None, [])
        async with network.client() as http:
            await noting(contacts(name, http)).add_note("../x?y=1", NOTE)
        assert "/..%2Fx%3Fy%3D1/" in str(network.requests[-1].url)
