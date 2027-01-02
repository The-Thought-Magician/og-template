"""Units of the Azure function apps: the routes, the refusals before any database call, and the
rules for names, bodies and keys. No database and no network are used here."""

import json
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

import pytest
from starlette.responses import Response

from app.cloud import auth
from app.cloud.call import Call, Refused, Request
from app.cloud.compute import azure_functions as functions
from app.cloud.compute import azure_functions_arm as arm
from app.cloud.compute.settings_azure import AzureFunctionsSettings
from app.config import Settings

SUB = "11111111-2222-3333-4444-555555555555"
GROUP = "rg-one"
APPS = f"/subscriptions/{SUB}/resourceGroups/{GROUP}/providers/Microsoft.Web/sites"
NOW = datetime(2027, 1, 1, tzinfo=UTC)


def call_of(
    method: str = "GET",
    path: str = APPS,
    body: bytes = b"",
    query: str = "api-version=2025-05-01",
    headers: dict[str, str] | None = None,
) -> Call:
    request = Request(
        method=method,
        raw_path=path,
        query=query,
        headers=headers or {},
        body=body,
        request_id="req-1",
    )
    return Call(request, None, Settings(), NOW)  # type: ignore[arg-type]  # no database here


def refusal_of(work: Callable[..., Any], *args: Any) -> Refused:
    """The refusal that the call raises. Fails the test when the call answers instead."""
    try:
        work(*args)
    except Refused as refused:
        return refused
    raise AssertionError("the call was not refused")


def turn_on(monkeypatch: pytest.MonkeyPatch, **values: Any) -> None:
    on = AzureFunctionsSettings(cloud_azure_functions=True, **values)
    monkeypatch.setattr(functions, "azure_functions_settings", lambda: on)


def test_matches_only_the_web_sites_paths() -> None:
    assert functions.matches(APPS, "", {})
    assert functions.matches(f"/subscriptions/{SUB}/providers/Microsoft.Web/sites", "", {})
    assert functions.matches(f"{APPS}/app-one/functions/fn", "", {})
    farm = f"/subscriptions/{SUB}/resourceGroups/{GROUP}/providers/Microsoft.Web/serverfarms"
    assert not functions.matches(farm, "", {})
    assert not functions.matches("/secrets/name", "", {})


def test_routes_name_each_shape_and_its_methods() -> None:
    assert functions.route(APPS, "GET")[0] == "apps"
    assert functions.route(f"{APPS}/app-one", "PUT")[0] == "app"
    assert functions.route(f"{APPS}/app-one/restart", "POST")[1]["action"] == "restart"
    assert functions.route(f"{APPS}/app-one/functions/fn/keys/default", "PUT")[0] == "function_key"
    assert (
        functions.route(f"{APPS}/app-one/host/default/functionKeys/k1", "DELETE")[0] == "host_key"
    )


def test_a_shape_that_is_not_built_is_an_invalid_address() -> None:
    assert refusal_of(functions.route, f"{APPS}/app-one/slots/s1", "GET").code == "InvalidUri"
    assert (
        refusal_of(functions.route, f"{APPS}/app-one/functions/admin/token", "GET").code
        == "InvalidUri"
    )


def test_a_method_the_address_does_not_take_is_refused() -> None:
    refusal = refusal_of(functions.route, f"{APPS}/app-one/start", "GET")
    assert refusal.code == "MethodNotAllowed"
    assert refusal.status == 405


def test_api_version_is_required_and_fixed() -> None:
    functions.check_api_version("api-version=2025-05-01")
    assert refusal_of(functions.check_api_version, "").code == "MissingApiVersionParameter"
    old = "api-version=2019-01-01"
    assert refusal_of(functions.check_api_version, old).code == "InvalidApiVersionParameter"


def test_names_follow_the_azure_patterns() -> None:
    assert arm.check(arm.APP_NAME, "app-one", "function app name") == "app-one"
    assert refusal_of(arm.check, arm.APP_NAME, "-bad", "name").code == "InvalidResourceName"
    assert refusal_of(arm.check, arm.APP_NAME, "a", "name").code == "InvalidResourceName"
    assert refusal_of(arm.check, arm.RESOURCE_GROUP, "group.", "name").code == "InvalidResourceName"
    assert (
        refusal_of(arm.check, arm.SUBSCRIPTION, "not-a-guid", "name").code == "InvalidResourceName"
    )
    assert refusal_of(arm.check, arm.KEY_VALUE, "short", "name").code == "InvalidResourceName"


def test_only_supported_properties_pass_and_others_are_refused() -> None:
    arm.only_keys({"httpsOnly": True}, arm.SITE_PROPERTIES, "properties")
    refusal = refusal_of(arm.only_keys, {"serverFarmId": "x"}, arm.SITE_PROPERTIES, "properties")
    assert refusal.code == "InvalidRequestContent"
    assert "serverFarmId" in refusal.message


def test_a_body_must_be_a_json_object() -> None:
    assert refusal_of(arm.json_body, call_of("PUT", body=b"")).code == "InvalidRequestContent"
    assert refusal_of(arm.json_body, call_of("PUT", body=b"[1]")).code == "InvalidRequestContent"
    assert refusal_of(arm.json_body, call_of("PUT", body=b"{")).code == "InvalidRequestContent"
    assert arm.json_body(call_of("PUT", body=b'{"a": 1}')) == {"a": 1}


def test_a_body_nested_too_deeply_is_refused() -> None:
    deep: Any = 1
    for _ in range(arm.MAX_DEPTH + 2):
        deep = [deep]
    body = json.dumps({"a": deep}).encode()
    assert refusal_of(arm.json_body, call_of("PUT", body=body)).code == "InvalidRequestContent"


def test_tags_and_settings_have_their_limits() -> None:
    assert arm.tags_of({"env": "dev"}) == {"env": "dev"}
    too_many = {str(i): "x" for i in range(arm.MAX_TAGS + 1)}
    assert refusal_of(arm.tags_of, too_many).code == "InvalidRequestContent"
    assert arm.settings_of([{"name": "A", "value": "1"}], 10) == {"A": "1"}
    extra = [{"name": "A", "value": "1", "slot": True}]
    assert refusal_of(arm.settings_of, extra, 10).code == "InvalidRequestContent"
    assert refusal_of(arm.settings_of, "not a list", 10).code == "InvalidRequestContent"


def test_a_key_with_no_prefix_can_use_no_function_app() -> None:
    no_prefix = auth.Caller(key_id="k", queue_prefix=None, group_prefix=None, function_prefix=None)
    with_prefix = auth.Caller(
        key_id="k", queue_prefix=None, group_prefix=None, function_prefix="team-"
    )
    assert not arm.may_use_app(no_prefix, "team-app")
    assert arm.may_use_app(with_prefix, "team-app")
    assert not arm.may_use_app(with_prefix, "other-app")


async def test_off_by_default_every_call_is_refused_before_anything_else() -> None:
    with pytest.raises(Refused) as caught:
        await functions.answer(call_of())
    assert caught.value.code == "FeatureNotEnabled"
    assert caught.value.status == 409


async def test_when_on_a_missing_bearer_is_refused_with_401(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    turn_on(monkeypatch)
    with pytest.raises(Refused) as caught:
        await functions.answer(call_of())
    assert caught.value.code == "AuthenticationFailed"
    assert caught.value.status == 401


def test_render_uses_the_arm_error_shape() -> None:
    response = arm.render(Refused("ResourceNotFound", "Not here.", 404), "req-9")
    assert isinstance(response, Response)
    assert response.status_code == 404
    assert response.headers["x-ms-request-id"] == "req-9"
    assert json.loads(bytes(response.body)) == {
        "error": {"code": "ResourceNotFound", "message": "Not here."}
    }


def test_site_and_function_shapes_use_the_resource_ids() -> None:
    site = arm.site_json(SUB, GROUP, "app-one", "westus", "functionapp", {}, True, "Running")
    assert site["id"].endswith(f"/resourceGroups/{GROUP}/providers/Microsoft.Web/sites/app-one")
    assert site["properties"] == {"state": "Running", "httpsOnly": True, "siteConfig": {}}
    fn = arm.function_json(SUB, GROUP, "app-one", "fn", "python", False, {}, {})
    assert fn["id"].endswith("/sites/app-one/functions/fn")
    assert fn["properties"]["name"] == "fn"


def test_a_new_key_fits_the_key_value_pattern() -> None:
    assert arm.KEY_VALUE.fullmatch(arm.new_key())


def test_the_key_room_refuses_at_the_limit() -> None:
    arm.check_key_room(4, 5)
    assert refusal_of(arm.check_key_room, 5, 5).code == "QuotaExceeded"


def test_the_web_client_version_of_2026_is_answered_with_the_2025_shapes() -> None:
    """The official web client 11.1.0 sends 2026-08-01 by default; it is answered too."""
    from app.cloud.compute import azure_functions as af
    from app.cloud.compute import azure_functions_arm as arm

    assert arm.NEWER_API_VERSION == "2026-08-01"
    af.check_api_version(f"api-version={arm.NEWER_API_VERSION}")
    with pytest.raises(Refused):
        af.check_api_version("api-version=2024-01-01")
