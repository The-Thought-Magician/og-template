"""Tests of the second pass over the Entra identity part: digit checks, the redirect addresses, the
response modes, logout and UserInfo, device decline, restore of deleted objects, extension
properties,
the member delta, and the membership checks.

The pure tests need no database. The others run against the test database, as the other cloud tests
do, with the handlers called directly (the Graph bearer check is in test_identity_azure.py).
"""

import base64
import hashlib
import json
import os
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from urllib.parse import parse_qsl, urlsplit

import pytest
from pydantic import SecretStr
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from starlette.responses import Response

from app.cloud import auth
from app.cloud.call import Call, Refused, Request
from app.cloud.identity import (
    azure_app_parts,
    azure_apps,
    azure_checks,
    azure_deleted,
    azure_delta,
    azure_device,
    azure_groups,
    azure_login,
    azure_logout,
    azure_odata,
    azure_pages,
    azure_tokens,
    azure_users,
)
from app.cloud.identity.azure_objects import GROUPS
from app.cloud.identity.tables_azure import EntraApp, EntraAppSecret
from app.config import Settings

NOW = datetime(2030, 1, 1, tzinfo=UTC)
TEST_DATABASE_URL = os.environ["TEST_DATABASE_URL"]
GRAPH = "https://graph.microsoft.com/v1.0/"


def _settings(settings: Settings) -> Settings:
    return settings.model_copy(
        update={
            "cloud_secret": SecretStr("a long test secret for the identity calls"),
            "cloud_public_url": "https://cloud.test",
            "identity_azure_enabled": True,
        }
    )


def _call(
    session: AsyncSession,
    settings: Settings,
    method: str,
    body: object = None,
    query: str = "",
    headers: dict[str, str] | None = None,
) -> Call:
    head = {"content-type": "application/json", "host": "cloud.test", **(headers or {})}
    payload = json.dumps(body).encode() if body is not None else b""
    request = Request(method, "/v1.0/x", query, head, payload, "req-test")
    return Call(request=request, session=session, settings=settings, now=NOW)


def _data(response: Response) -> dict:
    return json.loads(bytes(response.body))


@pytest.fixture
async def session(tables: None) -> AsyncIterator[AsyncSession]:
    engine = create_async_engine(TEST_DATABASE_URL)
    async with engine.connect() as connection:
        trans = await connection.begin()
        yield AsyncSession(bind=connection, expire_on_commit=False)
        await trans.rollback()
    await engine.dispose()


# ---- pure tests
# -----------------------------------------------------------------------------------


def test_digits_are_ascii_only() -> None:
    assert azure_odata.is_number("12")
    assert not azure_odata.is_number("²")  # str.isdigit() takes it, int() refuses it
    assert not azure_odata.is_number("")


def test_top_refuses_a_superscript_digit_instead_of_crashing() -> None:
    with pytest.raises(Refused) as refused:
        azure_odata._top("²")
    assert refused.value.status == 400


def test_delta_takes_only_id_equal_filters() -> None:
    assert azure_delta._ids("id eq 'a' or id eq 'b'") == ("a", "b")
    assert azure_delta._ids(None) is None
    with pytest.raises(Refused):
        azure_delta._ids("displayName eq 'x'")
    with pytest.raises(Refused):
        azure_delta._ids(" or ".join(f"id eq '{n}'" for n in range(51)))


def test_delta_token_refuses_a_superscript_cursor() -> None:
    assert azure_delta.decode("chg:5:7") == azure_delta.Token("chg", 5, "7")
    with pytest.raises(Refused):
        azure_delta.decode("chg:5:²")
    with pytest.raises(Refused):
        azure_delta.decode("full:²:")


def test_form_post_page_escapes_and_names_its_script_hash() -> None:
    response = azure_pages.form_post("https://app.test/cb", {"code": "<x>", "state": "s"})
    digest = base64.b64encode(hashlib.sha256(azure_pages.FORM_SCRIPT.encode()).digest()).decode()
    assert f"script-src 'sha256-{digest}'" in response.headers["content-security-policy"]
    body = bytes(response.body).decode()
    assert "&lt;x&gt;" in body
    assert "<x>" not in body
    assert 'action="https://app.test/cb"' in body


def test_back_puts_the_result_in_the_fragment_or_the_query() -> None:
    fragment = azure_login.back("https://app.test/cb?a=1", "s1", {"code": "c"}, "fragment")
    location = fragment.headers["location"]
    assert location.startswith("https://app.test/cb?a=1#")
    assert dict(parse_qsl(urlsplit(location).fragment)) == {"code": "c", "state": "s1"}
    query = azure_login.back("https://app.test/cb", "s1", {"code": "c"}, "query")
    assert dict(parse_qsl(urlsplit(query.headers["location"]).query)) == {
        "code": "c",
        "state": "s1",
    }


def test_redirect_input_sets_only_redirect_uris() -> None:
    found = azure_app_parts.redirect_input({"web": {"redirectUris": ["https://app.test/cb"]}})
    assert found == {"web": ["https://app.test/cb"]}
    with pytest.raises(Refused):
        azure_app_parts.redirect_input({"web": {"redirectUris": [], "logoutUrl": "https://x.test"}})
    with pytest.raises(Refused):
        azure_app_parts.redirect_input({"spa": {"redirectUris": ["https://app.test/#frag"]}})
    with pytest.raises(Refused):
        azure_app_parts.redirect_input({"publicClient": {"redirectUris": ["no-scheme"]}})


def test_extension_name_matches_graph_example() -> None:
    app = EntraApp(
        id="x", app_id="25883231-668a-43a7-80b2-5685c3f874bc", display_name="a", created_at=NOW
    )
    assert (
        azure_app_parts.extension_name(app, "jobGroup")
        == "extension_25883231668a43a780b25685c3f874bc_jobGroup"
    )


def test_extension_input_validates_each_field() -> None:
    good = {
        "name": "jobGroup",
        "dataType": "String",
        "isMultiValued": True,
        "targetObjects": ["User"],
    }
    assert azure_app_parts.extension_input(good) == ("jobGroup", "String", True, ["User"])
    for bad in (
        good | {"name": "job-group"},
        good | {"dataType": "Float"},
        good | {"targetObjects": ["Robot"]},
        good | {"targetObjects": []},
        good | {"isMultiValued": "yes"},
    ):
        with pytest.raises(Refused):
            azure_app_parts.extension_input(bad)


def test_deleted_snapshot_keeps_bytes_and_times() -> None:
    row = EntraAppSecret(
        key_id="k1",
        app_object_id="a1",
        display_name="",
        hint="abc",
        start_at=NOW,
        end_at=NOW + timedelta(days=1),
        secret=b"\x00\xff",
    )
    values = azure_deleted.columns_of(row)
    back = azure_deleted.rebuild(EntraAppSecret, values)
    assert back.secret == b"\x00\xff"
    assert back.start_at == NOW
    assert back.end_at == NOW + timedelta(days=1)


def test_user_principal_name_is_kept_in_lower_case() -> None:
    assert azure_users._upn({"userPrincipalName": "Alice@Example.com"}) == "alice@example.com"


async def test_userinfo_refuses_a_request_with_no_token() -> None:
    # No token: the check stops before the database or the settings are read.
    call = Call(
        request=Request("GET", "/oidc/userinfo", "", {}, b"", "req-test"),
        session=None,  # type: ignore[arg-type]
        settings=None,  # type: ignore[arg-type]
        now=NOW,
    )
    response = await azure_tokens.userinfo(call)
    assert response.status_code == 401
    assert response.headers["www-authenticate"] == 'Bearer error="invalid_token"'


async def test_logout_refuses_other_methods() -> None:
    call = Call(
        request=Request("PUT", "/x", "", {}, b"", "req-test"),
        session=None,  # type: ignore[arg-type]
        settings=None,  # type: ignore[arg-type]
        now=NOW,
    )
    response = await azure_logout.answer(call, "tenant")
    assert response.status_code == 405


# ---- database tests
# -------------------------------------------------------------------------------


async def _make_app(session: AsyncSession, settings: Settings) -> dict:
    response = await azure_apps.run(
        _call(
            session,
            settings,
            "POST",
            {"displayName": "Shop", "web": {"redirectUris": ["https://app.test/cb"]}},
        ),
        [],
    )
    assert response.status_code == 201
    return _data(response)


async def test_redirect_addresses_are_stored_and_read_back(
    session: AsyncSession, settings: Settings
) -> None:
    settings = _settings(settings)
    app = await _make_app(session, settings)
    assert app["web"] == {"redirectUris": ["https://app.test/cb"]}
    assert app["spa"] == {"redirectUris": []}
    fetched = await azure_apps.run(_call(session, settings, "GET"), [app["id"]])
    assert _data(fetched)["web"]["redirectUris"] == ["https://app.test/cb"]


async def test_deleted_application_comes_back_with_its_secret_and_address(
    session: AsyncSession, settings: Settings
) -> None:
    settings = _settings(settings)
    app = await _make_app(session, settings)
    await azure_apps.run(_call(session, settings, "DELETE"), [app["id"]])
    restored = await azure_apps.run(_call(session, settings, "POST"), [app["id"], "restore"])
    assert restored.status_code == 200
    assert _data(restored)["web"]["redirectUris"] == ["https://app.test/cb"]


async def test_extension_property_is_named_as_graph_names_it(
    session: AsyncSession, settings: Settings
) -> None:
    settings = _settings(settings)
    app = await _make_app(session, settings)
    body = {
        "name": "jobGroup",
        "dataType": "String",
        "isMultiValued": True,
        "targetObjects": ["User"],
    }
    made = await azure_apps.run(
        _call(session, settings, "POST", body), [app["id"], "extensionProperties"]
    )
    assert made.status_code == 201
    assert _data(made)["name"] == f"extension_{app['appId'].replace('-', '')}_jobGroup"


async def test_logout_goes_back_only_to_a_registered_address(
    session: AsyncSession, settings: Settings
) -> None:
    settings = _settings(settings)
    await _make_app(session, settings)
    tenant = auth.azure_tenant(settings)
    inside = _call(
        session,
        settings,
        "GET",
        query="post_logout_redirect_uri=https%3A%2F%2Fapp.test%2Fcb&state=s",
    )
    sent = await azure_logout.answer(inside, tenant)
    assert sent.status_code == 302
    assert sent.headers["location"] == "https://app.test/cb?state=s"
    outside = _call(
        session, settings, "GET", query="post_logout_redirect_uri=https%3A%2F%2Fevil.test"
    )
    shown = await azure_logout.answer(outside, tenant)
    assert shown.status_code == 200


async def test_device_decline_is_reported_on_the_next_poll(
    session: AsyncSession, settings: Settings
) -> None:
    settings = _settings(settings)
    app = await _make_app(session, settings)
    tenant = auth.azure_tenant(settings)
    made = await azure_device.devicecode(
        _call(session, settings, "POST"), tenant, {"client_id": app["appId"], "scope": "openid"}
    )
    body = _data(made)
    user_code = body["user_code"].replace("-", "")
    await azure_device.decline(_call(session, settings, "POST"), {"device_user_code": user_code})
    polled = await azure_device.poll(
        _call(session, settings, "POST"),
        tenant,
        {"client_id": app["appId"], "device_code": body["device_code"]},
    )
    assert json.loads(bytes(polled.body))["error"] == "authorization_declined"


async def test_member_delta_reports_a_removed_member(
    session: AsyncSession, settings: Settings
) -> None:
    settings = _settings(settings)
    group = _data(
        await azure_groups.run(
            _call(session, settings, "POST", {"displayName": "Team", "securityEnabled": True}), []
        )
    )
    user = _data(
        await azure_users.run(
            _call(
                session,
                settings,
                "POST",
                {
                    "accountEnabled": True,
                    "displayName": "Ann",
                    "mailNickname": "ann",
                    "userPrincipalName": "ann@example.com",
                    "passwordProfile": {"password": "a long test password"},
                },
            ),
            [],
        )
    )
    ref = {"@odata.id": f"{GRAPH}users/{user['id']}"}
    await azure_groups.run(_call(session, settings, "POST", ref), [group["id"], "members", "$ref"])
    first = await azure_delta.delta(
        _call(session, settings, "GET", query="$select=members"), GROUPS
    )
    link = _data(first)["@odata.deltaLink"]
    await azure_groups.run(
        _call(session, settings, "DELETE"), [group["id"], "members", user["id"], "$ref"]
    )
    second = await azure_delta.delta(
        _call(session, settings, "GET", query=urlsplit(link).query), GROUPS
    )
    item = _data(second)["value"][0]
    assert item["id"] == group["id"]
    assert item["members@delta"][0]["id"] == user["id"]
    assert item["members@delta"][0]["@removed"] == {"reason": "deleted"}


async def test_check_member_groups_follows_nested_security_groups(
    session: AsyncSession, settings: Settings
) -> None:
    settings = _settings(settings)
    outer = _data(
        await azure_groups.run(
            _call(session, settings, "POST", {"displayName": "Outer", "securityEnabled": True}), []
        )
    )
    inner = _data(
        await azure_groups.run(
            _call(session, settings, "POST", {"displayName": "Inner", "securityEnabled": True}), []
        )
    )
    await azure_groups.run(
        _call(session, settings, "POST", {"@odata.id": f"{GRAPH}groups/{inner['id']}"}),
        [outer["id"], "members", "$ref"],
    )
    user = _data(
        await azure_users.run(
            _call(
                session,
                settings,
                "POST",
                {
                    "accountEnabled": True,
                    "displayName": "Bo",
                    "mailNickname": "bo",
                    "userPrincipalName": "bo@example.com",
                    "passwordProfile": {"password": "a long test password"},
                },
            ),
            [],
        )
    )
    await azure_groups.run(
        _call(session, settings, "POST", {"@odata.id": f"{GRAPH}users/{user['id']}"}),
        [inner["id"], "members", "$ref"],
    )
    body = {"groupIds": [outer["id"], "not-a-group"]}
    checked = await azure_checks.answer(
        _call(session, settings, "POST", body), user["id"], "user", "checkMemberGroups"
    )
    assert _data(checked) == {"value": [outer["id"]]}
    found = await azure_checks.answer(
        _call(session, settings, "POST", {}), user["id"], "user", "getMemberGroups"
    )
    assert _data(found) == {"value": sorted([outer["id"], inner["id"]])}
