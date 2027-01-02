"""Storage sign-in, each refusal: a Shared Key call with no date, a date that is not one, or an
account that is not the one signed; a signature with a bad expiry, an unknown account or one
segment in its path; a delegated signature that lacks a field, names a key that is gone, has
expired, or does not allow the operation; and a call with no sign-in at all. Every refusal is
checked by its sentence, so a refusal for another reason does not pass."""

import base64
from datetime import UTC, datetime, timedelta
from urllib.parse import parse_qsl, urlencode

import pytest

from app import config
from app.cloud import auth
from app.cloud.call import Refused
from app.cloud.topics import storage_auth
from app.models import CloudKey

from .test_topics_azure_bearer import (
    ACCOUNT,
    VERSION,
    Setup,
    bearer,
    delegated_query,
    field,
    issue_key,
    key_fields,
    stamp,
    token,
)
from .test_topics_azure_bearer import setup as setup
from .test_topics_base import DATE, Sessions, check, shared_key
from .test_topics_base import sessions as sessions

SHARED = {"authorization": "SharedKey devacct:abc"}
SAS_PATH = "/devacct/app-jobs/messages"


async def make_account(sessions: Sessions, settings: config.Settings) -> str:
    async with sessions.begin() as session:
        return await storage_auth.make_key(session, settings, "devacct", None)


async def refused(
    sessions: Sessions,
    settings: config.Settings,
    raw_path: str,
    query: str,
    headers: dict[str, str],
    method: str = "GET",
) -> Refused:
    with pytest.raises(Refused) as caught:
        await check(sessions, settings, method, raw_path, query, headers)
    return caught.value


async def test_a_shared_key_call_with_no_date_is_refused(
    sessions: Sessions, cloud_settings: config.Settings
) -> None:
    await make_account(sessions, cloud_settings)
    reason = await refused(sessions, cloud_settings, SAS_PATH, "", dict(SHARED))
    assert reason.message == "The request has no x-ms-date header."


async def test_a_shared_key_date_that_is_not_a_date_is_refused(
    sessions: Sessions, cloud_settings: config.Settings
) -> None:
    await make_account(sessions, cloud_settings)
    headers = {**SHARED, "x-ms-date": "next tuesday"}
    reason = await refused(sessions, cloud_settings, SAS_PATH, "", headers)
    assert reason.message == "The request date is not a date."


async def test_an_authorization_that_is_not_a_shared_key_is_refused(
    sessions: Sessions, cloud_settings: config.Settings
) -> None:
    reason = await refused(sessions, cloud_settings, SAS_PATH, "", {"authorization": "Basic x"})
    assert reason.message == "The Authorization header is not a Shared Key."


async def test_a_shared_key_for_another_account_in_the_path_is_refused(
    sessions: Sessions, cloud_settings: config.Settings
) -> None:
    await make_account(sessions, cloud_settings)
    headers = {**SHARED, "x-ms-date": DATE}
    reason = await refused(sessions, cloud_settings, "/other/app-jobs/messages", "", headers)
    assert reason.message == "The account in the path is not the one signed."


async def test_a_shared_key_whose_account_has_no_secret_is_refused_as_missing_its_key(
    sessions: Sessions, cloud_settings: config.Settings
) -> None:
    async with sessions.begin() as session:
        session.add(CloudKey(id="devacct", cloud=storage_auth.KIND, secret=None))
    headers = {**SHARED, "x-ms-date": DATE}
    reason = await refused(sessions, cloud_settings, SAS_PATH, "", headers)
    assert reason.message == "The account key is missing."


async def test_a_shared_key_is_checked_against_the_account_key(
    sessions: Sessions, cloud_settings: config.Settings
) -> None:
    key = await make_account(sessions, cloud_settings)
    headers = {"x-ms-date": DATE, "x-ms-version": VERSION}
    headers["authorization"] = shared_key(key, "GET", SAS_PATH, "", headers)
    caller = await check(sessions, cloud_settings, "GET", SAS_PATH, "", headers)
    assert caller.key_id == "devacct"
    other = {**headers, "authorization": shared_key(key, "GET", SAS_PATH, "x=1", headers)}
    reason = await refused(sessions, cloud_settings, SAS_PATH, "", other)
    assert reason.message.startswith("Server failed to authenticate the request")


async def test_a_signature_with_an_expiry_that_is_not_a_date_is_refused(
    sessions: Sessions, cloud_settings: config.Settings
) -> None:
    await make_account(sessions, cloud_settings)
    reason = await refused(sessions, cloud_settings, SAS_PATH, "sig=abc&se=tomorrow", {})
    assert reason.message == "The signature expiry is not a date."


async def test_a_signature_for_an_unknown_account_is_refused(
    sessions: Sessions, cloud_settings: config.Settings
) -> None:
    reason = await refused(sessions, cloud_settings, "/nobody/app-jobs", "sig=abc", {})
    assert reason.message == "The account is not known."


async def test_a_signature_must_name_a_queue_in_its_path(
    sessions: Sessions, cloud_settings: config.Settings
) -> None:
    await make_account(sessions, cloud_settings)
    reason = await refused(sessions, cloud_settings, "/devacct", "sig=abc", {})
    assert reason.message == "A signature names one queue, in the path."


async def test_a_call_with_no_sign_in_at_all_is_refused(
    sessions: Sessions, cloud_settings: config.Settings
) -> None:
    reason = await refused(sessions, cloud_settings, SAS_PATH, "", {})
    assert reason.message.startswith("No authentication was sent")


# Delegated signatures ------------------------------------------------------------------------


def window(setup_: Setup, **changes: str) -> dict[str, str]:
    """The fields of a user delegation key that is valid now, for the client's tenant."""
    now = datetime.now(UTC)
    fields = {
        "skoid": setup_.client,
        "sktid": auth.azure_tenant(setup_.settings),
        "skt": stamp(now - timedelta(minutes=5)),
        "ske": stamp(now + timedelta(hours=1)),
        "sks": "q",
        "skv": VERSION,
    }
    return fields | changes


async def test_a_delegated_signature_that_lacks_a_field_is_refused(setup: Setup) -> None:
    fields = window(setup)
    value = storage_auth.delegation_value(setup.settings, ACCOUNT, fields)
    full = delegated_query(value, fields, "r")
    partial = urlencode([(k, v) for k, v in parse_qsl(full) if k != "skv"])
    sent = await setup.http.get(f"/{ACCOUNT}/app-jobs/messages?{partial}")
    assert sent.status_code == 403
    assert "The signature lacks skv." in sent.text


async def test_a_delegated_signature_whose_key_is_gone_is_refused(setup: Setup) -> None:
    fields = window(setup, skoid="not-one-of-our-keys")
    value = storage_auth.delegation_value(setup.settings, ACCOUNT, fields)
    sent = await setup.http.get(
        f"/{ACCOUNT}/app-jobs/messages?{delegated_query(value, fields, 'r')}"
    )
    assert sent.status_code == 403
    assert "The key that signed this is gone." in sent.text


async def test_a_delegated_signature_that_has_expired_is_refused(setup: Setup) -> None:
    now = datetime.now(UTC)
    good = token(setup.settings, setup.client)
    await setup.http.put(f"/{ACCOUNT}/app-jobs", headers=bearer(good))
    root = await issue_key(setup, good, now, now + timedelta(hours=2))
    value = base64.b64decode(field(root, "Value"))
    expired = stamp(now - timedelta(minutes=1))
    sent = await setup.http.get(
        f"/{ACCOUNT}/app-jobs/messages?"
        f"{delegated_query(value, key_fields(root), 'r', expiry=expired)}"
    )
    assert sent.status_code == 403
    assert "the signature has expired" in sent.text


async def test_a_delegated_signature_for_an_operation_it_does_not_allow_is_refused(
    setup: Setup,
) -> None:
    fields = window(setup)
    value = storage_auth.delegation_value(setup.settings, ACCOUNT, fields)
    sent = await setup.http.get(
        f"/{ACCOUNT}/app-jobs/messages?{delegated_query(value, fields, 'a')}"
    )
    assert sent.status_code == 403
    assert "does not allow this operation" in sent.text


async def test_a_bearer_issued_for_a_client_key_is_accepted_by_the_storage_queues(
    setup: Setup,
) -> None:
    now = datetime.now(UTC)
    await setup.http.put(
        f"/{ACCOUNT}/app-jobs", headers=bearer(token(setup.settings, setup.client))
    )
    issued = storage_auth.issue_bearer(setup.settings, setup.client, now)
    sent = await setup.http.get(f"/{ACCOUNT}/app-jobs/messages", headers=bearer(issued))
    assert sent.status_code == 200, sent.text
