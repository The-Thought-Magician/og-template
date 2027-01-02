"""API Gateway through the HTTP door, for the parts the first gateway tests do not reach: the
labels of an API and its config, the one OpenAPI document a config may hold, the gateways that
name a config of another project or a name that is not valid, the gateway list in pages, and the
routes the proxy reads, which leave out a gateway that is not active or whose config is gone."""

from datetime import UTC, datetime

from fastapi import FastAPI

from app import config
from app.cloud.network import google_config
from app.cloud.network import google_gateway as gateway
from app.cloud.network import google_store as store

from .network_google_support import (
    GATEWAY,
    GATEWAY_AUD,
    Google,
    google,  # noqa: F401 (the fixtures are used by name)
    openapi_contents,
    switches,  # noqa: F401 (the fixtures are used by name)
)

PTR = "projects/p1/locations/global/apis/api-a/configs/cfg-a"


def _document() -> dict[str, list[dict[str, object]]]:
    return {
        "openapiDocuments": [{"document": {"path": "openapi.json", "contents": openapi_contents()}}]
    }


async def test_apis_configs_and_gateways_are_checked_and_labelled(google: Google) -> None:
    api = await google.send(
        GATEWAY_AUD,
        "POST",
        f"{GATEWAY}/apis?apiId=api-a",
        {"displayName": "A", "labels": {"env": "t"}},
    )
    assert api.status_code == 200, api.text
    too_many = {str(i): "v" for i in range(65)}
    refused_api = await google.send(
        GATEWAY_AUD, "POST", f"{GATEWAY}/apis?apiId=api-l", {"labels": too_many}
    )
    assert refused_api.status_code == 400
    config_made = await google.send(
        GATEWAY_AUD,
        "POST",
        f"{GATEWAY}/apis/api-a/configs?apiConfigId=cfg-a",
        {**_document(), "labels": {"env": "t"}},
    )
    assert config_made.status_code == 200, config_made.text
    two = {"openapiDocuments": _document()["openapiDocuments"] * 2}
    assert (
        await google.send(
            GATEWAY_AUD, "POST", f"{GATEWAY}/apis/api-a/configs?apiConfigId=cfg-two", two
        )
    ).status_code == 501, "one OpenAPI document per config is run here"
    bare = {"openapiDocuments": [{"document": {"path": "openapi.json"}}]}
    assert (
        await google.send(
            GATEWAY_AUD, "POST", f"{GATEWAY}/apis/api-a/configs?apiConfigId=cfg-b", bare
        )
    ).status_code == 400, "a document needs its contents"
    other = "projects/other/locations/global/apis/api-a/configs/cfg-a"
    assert (
        await google.send(
            GATEWAY_AUD, "POST", f"{GATEWAY}/gateways?gatewayId=gw-x", {"apiConfig": other}
        )
    ).status_code == 400
    bad_name = "projects/p1/locations/global/apis/api-a/config/cfg-a"
    assert (
        await google.send(
            GATEWAY_AUD, "POST", f"{GATEWAY}/gateways?gatewayId=gw-y", {"apiConfig": bad_name}
        )
    ).status_code == 400
    made = await google.send(
        GATEWAY_AUD,
        "POST",
        f"{GATEWAY}/gateways?gatewayId=gw-a",
        {"apiConfig": PTR, "labels": {"env": "t"}},
    )
    assert made.status_code == 200, made.text
    assert (
        await google.send(
            GATEWAY_AUD, "POST", f"{GATEWAY}/gateways?gatewayId=gw-b", {"apiConfig": PTR}
        )
    ).status_code == 200
    page = await google.send(GATEWAY_AUD, "GET", f"{GATEWAY}/gateways", params={"pageSize": 1})
    assert len(page.json()["gateways"]) == 1
    second = await google.send(
        GATEWAY_AUD,
        "GET",
        f"{GATEWAY}/gateways",
        params={"pageSize": 1, "pageToken": page.json()["nextPageToken"]},
    )
    assert second.json()["gateways"][0]["name"].endswith("gw-b")
    patched = await google.send(
        GATEWAY_AUD, "PATCH", f"{GATEWAY}/gateways/gw-a", {"labels": {"env": "prod"}}
    )
    assert patched.status_code == 200, patched.text
    read = await google.send(GATEWAY_AUD, "GET", f"{GATEWAY}/gateways/gw-a")
    assert read.json()["labels"] == {"env": "prod"}


async def test_the_routes_of_a_gateway_leave_out_one_not_active_or_with_no_config(
    google: Google, cloud: FastAPI, cloud_settings: config.Settings
) -> None:
    await google.send(GATEWAY_AUD, "POST", f"{GATEWAY}/apis?apiId=api-a", {"displayName": "A"})
    await google.send(
        GATEWAY_AUD, "POST", f"{GATEWAY}/apis/api-a/configs?apiConfigId=cfg-a", _document()
    )
    await google.send(GATEWAY_AUD, "POST", f"{GATEWAY}/gateways?gatewayId=gw-a", {"apiConfig": PTR})
    now = datetime.now(UTC)
    async with cloud.state.sessions.begin() as session:
        before = await google_config.config(session, cloud_settings)
        await store.create(
            session, gateway.SERVICE, "p1", gateway.GATEWAYS, "gw-new",
            {"apiConfig": PTR, "state": "CREATING"}, now, kind="Gateway", location="global",
        )  # fmt: skip
        await store.create(
            session, gateway.SERVICE, "p1", gateway.GATEWAYS, "gw-gone",
            {"apiConfig": PTR.replace("cfg-a", "gone"), "state": "ACTIVE"},
            now, kind="Gateway", location="global",
        )  # fmt: skip
        after = await google_config.config(session, cloud_settings)
    assert sorted(after.gateways) == sorted(before.gateways), "the two new gateways are left out"
    assert after.gateways, "the active gateway with its config is served"


async def test_a_config_takes_labels_and_a_gateway_moves_to_another_config(google: Google) -> None:
    await google.send(GATEWAY_AUD, "POST", f"{GATEWAY}/apis?apiId=api-a", {"displayName": "A"})
    for name in ("cfg-a", "cfg-b"):
        made = await google.send(
            GATEWAY_AUD, "POST", f"{GATEWAY}/apis/api-a/configs?apiConfigId={name}", _document()
        )
        assert made.status_code == 200, made.text
    labels = await google.send(
        GATEWAY_AUD, "PATCH", f"{GATEWAY}/apis/api-a/configs/cfg-b", {"labels": {"env": "t"}}
    )
    assert labels.status_code == 200, labels.text
    ptr_b = "projects/p1/locations/global/apis/api-a/configs/cfg-b"
    assert (
        await google.send(
            GATEWAY_AUD, "POST", f"{GATEWAY}/gateways?gatewayId=gw-a", {"apiConfig": PTR}
        )
    ).status_code == 200
    moved = await google.send(
        GATEWAY_AUD, "PATCH", f"{GATEWAY}/gateways/gw-a", {"apiConfig": ptr_b}
    )
    assert moved.status_code == 200, moved.text
    freed = await google.send(GATEWAY_AUD, "DELETE", f"{GATEWAY}/apis/api-a/configs/cfg-a")
    assert freed.status_code == 200, "a config no gateway uses any more can be deleted"
