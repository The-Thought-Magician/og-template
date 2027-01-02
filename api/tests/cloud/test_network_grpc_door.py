"""API Gateway and Certificate Manager over real gRPC, on a local channel: every resource is made,
read, listed, changed and removed, the operations hold the resource and are the same ones the REST
door reads, and a refusal has the gRPC status that the REST door names."""

import base64
from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

import grpc
import pytest
from fastapi import FastAPI
from google.protobuf import empty_pb2
from google.protobuf.message import Message

from app import config
from app.cloud.network import grpc_google
from app.cloud.network.settings_google import google_network_settings

from .network_google_support import (
    CERT_AUD,
    GATEWAY,
    GATEWAY_AUD,
    Google,
    ca_pem,
    google,  # noqa: F401 (the fixtures are used by name)
    leaf_pair,
    openapi_contents,
    self_signed,
    switches,  # noqa: F401 (the fixtures are used by name)
)

PARENT = "projects/p1/locations/global"
APIGATEWAY = "google.cloud.apigateway.v1.ApiGatewayService"
CERTMANAGER = "google.cloud.certificatemanager.v1.CertificateManager"


@dataclass
class Door:
    channel: grpc.aio.Channel
    google: Google

    def metadata(self, service: str) -> tuple[tuple[str, str], ...]:
        audience = GATEWAY_AUD if service == APIGATEWAY else CERT_AUD
        token = self_signed(self.google.file, audience, datetime.now(UTC))
        return (("authorization", f"Bearer {token}"),)

    async def call(
        self,
        service: str,
        method: str,
        fields: dict[str, Any],
        metadata: tuple[tuple[str, str], ...] | None = None,
    ) -> Any:
        table = grpc_google.classes()[service.rpartition(".")[0]]
        _, methods = grpc_google.SERVICES[service]
        request, response = next((q, r) for name, q, r in methods if name == method)
        answer = table["Operation" if response == grpc_google.LRO else response]
        send = self.channel.unary_unary(
            f"/{service}/{method}",
            request_serializer=table[request].SerializeToString,
            response_deserializer=answer.FromString,
        )
        signed = self.metadata(service) if metadata is None else metadata
        return await send(table[request](**fields), metadata=signed)

    async def refusal(
        self,
        service: str,
        method: str,
        fields: dict[str, Any],
        metadata: tuple[tuple[str, str], ...] | None = None,
    ) -> grpc.StatusCode:
        with pytest.raises(grpc.aio.AioRpcError) as refused:
            await self.call(service, method, fields, metadata)
        return refused.value.code()

    async def made(self, service: str, method: str, fields: dict[str, Any]) -> Any:
        """The resource in the operation of a Create or Update, once the operation is checked."""
        operation = await self.call(service, method, fields)
        inner = self.unpack(service, operation.response, method[6:])
        verb = "create" if method.startswith("Create") else "update"
        self.check(service, operation, verb, inner.name)
        return inner

    async def removed(self, service: str, method: str, name: str) -> None:
        operation = await self.call(service, method, {"name": name})
        assert operation.response.Is(empty_pb2.Empty.DESCRIPTOR)
        self.check(service, operation, "delete", name)

    def unpack(self, service: str, packed: Any, name: str) -> Any:
        cls: type[Message] = grpc_google.classes()[service.rpartition(".")[0]][name]
        inner = cls()
        assert packed.Unpack(inner), packed.type_url
        return inner

    def check(self, service: str, operation: Any, verb: str, target: str) -> None:
        metadata = self.unpack(service, operation.metadata, "OperationMetadata")
        assert operation.done
        assert operation.name.startswith(f"{PARENT}/operations/net-")
        assert (metadata.verb, metadata.target, metadata.api_version) == (verb, target, "v1")
        assert metadata.create_time.seconds > 0


@pytest.fixture
async def door(
    google: Google,  # noqa: F811 (the fixture)
    cloud: FastAPI,
    cloud_settings: config.Settings,
) -> AsyncIterator[Door]:
    server = grpc.aio.server()
    server.add_generic_rpc_handlers(
        tuple(grpc_google.grpc_handlers(cloud.state.sessions, cloud_settings))
    )
    port = server.add_insecure_port("127.0.0.1:0")
    await server.start()
    channel = grpc.aio.insecure_channel(f"127.0.0.1:{port}")
    yield Door(channel, google)
    await channel.close()
    await server.stop(None)


def _config() -> dict[str, Any]:
    # The message carries the file's bytes; its JSON form, which the REST answer reads, is base64.
    document = {"path": "openapi.json", "contents": base64.b64decode(openapi_contents())}
    return {"openapi_documents": [{"document": document}]}


async def test_apis_configs_and_gateways_are_made_read_changed_and_removed(door: Door) -> None:
    api = await door.made(
        APIGATEWAY,
        "CreateApi",
        {"parent": PARENT, "api_id": "api-a", "api": {"display_name": "A", "labels": {"e": "t"}}},
    )
    assert (api.name, api.display_name, dict(api.labels)) == (
        f"{PARENT}/apis/api-a",
        "A",
        {"e": "t"},
    )
    assert api.state == 2, "ACTIVE"
    assert await door.call(APIGATEWAY, "GetApi", {"name": api.name}) == api
    listed = await door.call(APIGATEWAY, "ListApis", {"parent": PARENT})
    assert list(listed.apis) == [api]
    changed = await door.made(
        APIGATEWAY,
        "UpdateApi",
        {
            "api": {"name": api.name, "display_name": "B"},
            "update_mask": {"paths": ["display_name"]},
        },
    )
    assert changed.display_name == "B"

    made = await door.made(
        APIGATEWAY,
        "CreateApiConfig",
        {"parent": api.name, "api_config_id": "cfg-a", "api_config": _config()},
    )
    assert made.name == f"{api.name}/configs/cfg-a"
    assert made.openapi_documents[0].document.contents.startswith(b"{")
    assert await door.call(APIGATEWAY, "GetApiConfig", {"name": made.name, "view": 2}) == made
    configs = await door.call(APIGATEWAY, "ListApiConfigs", {"parent": api.name})
    assert list(configs.api_configs) == [made]
    relabelled = await door.made(
        APIGATEWAY, "UpdateApiConfig", {"api_config": {"name": made.name, "labels": {"k": "v"}}}
    )
    assert dict(relabelled.labels) == {"k": "v"}

    gateway = await door.made(
        APIGATEWAY,
        "CreateGateway",
        {"parent": PARENT, "gateway_id": "gw-a", "gateway": {"api_config": made.name}},
    )
    assert (gateway.name, gateway.api_config) == (f"{PARENT}/gateways/gw-a", made.name)
    assert await door.call(APIGATEWAY, "GetGateway", {"name": gateway.name}) == gateway
    for number in (2, 3):
        await door.made(
            APIGATEWAY,
            "CreateGateway",
            {
                "parent": PARENT,
                "gateway_id": f"gw-{number}",
                "gateway": {"api_config": made.name},
            },
        )
    first = await door.call(APIGATEWAY, "ListGateways", {"parent": PARENT, "page_size": 2})
    rest_of = await door.call(
        APIGATEWAY,
        "ListGateways",
        {"parent": PARENT, "page_size": 2, "page_token": first.next_page_token},
    )
    assert len(first.gateways) == 2 and len(rest_of.gateways) == 1
    assert rest_of.next_page_token == ""
    renamed = await door.made(
        APIGATEWAY, "UpdateGateway", {"gateway": {"name": gateway.name, "display_name": "G"}}
    )
    assert renamed.display_name == "G"

    # A refusal has the status named by its code (calls.py): FAILED_PRECONDITION and ALREADY_EXISTS.
    assert (
        await door.refusal(APIGATEWAY, "DeleteApi", {"name": api.name})
        == grpc.StatusCode.FAILED_PRECONDITION
    )
    assert (
        await door.refusal(APIGATEWAY, "CreateApi", {"parent": PARENT, "api_id": "api-a"})
        == grpc.StatusCode.ALREADY_EXISTS
    )
    for name in ("gw-a", "gw-2", "gw-3"):
        await door.removed(APIGATEWAY, "DeleteGateway", f"{PARENT}/gateways/{name}")
    await door.removed(APIGATEWAY, "DeleteApiConfig", made.name)
    await door.removed(APIGATEWAY, "DeleteApi", api.name)
    assert not (await door.call(APIGATEWAY, "ListApis", {"parent": PARENT})).apis


async def test_certificates_maps_and_entries_are_made_read_changed_and_removed(door: Door) -> None:
    pem, key = leaf_pair("a.example.com")
    cert = await door.made(
        CERTMANAGER,
        "CreateCertificate",
        {
            "parent": PARENT,
            "certificate_id": "c-a",
            "certificate": {"self_managed": {"pem_certificate": pem, "pem_private_key": key}},
        },
    )
    assert cert.name == f"{PARENT}/certificates/c-a"
    assert cert.self_managed.pem_certificate == cert.pem_certificate
    assert cert.self_managed.pem_private_key == ""
    assert cert.expire_time.seconds > cert.create_time.seconds
    managed = await door.made(
        CERTMANAGER,
        "CreateCertificate",
        {
            "parent": PARENT,
            "certificate_id": "c-m",
            "certificate": {"managed": {"domains": ["m.example.com"]}},
        },
    )
    assert list(managed.san_dnsnames) == ["m.example.com"]
    assert managed.managed.state == 3, "ACTIVE"
    assert await door.call(CERTMANAGER, "GetCertificate", {"name": cert.name}) == cert
    listed = await door.call(CERTMANAGER, "ListCertificates", {"parent": PARENT})
    assert [item.name for item in listed.certificates] == [cert.name, managed.name]
    changed = await door.made(
        CERTMANAGER, "UpdateCertificate", {"certificate": {"name": cert.name, "description": "d"}}
    )
    assert changed.description == "d"

    cert_map = await door.made(
        CERTMANAGER,
        "CreateCertificateMap",
        {"parent": PARENT, "certificate_map_id": "m-a", "certificate_map": {}},
    )
    assert cert_map.name == f"{PARENT}/certificateMaps/m-a"
    assert await door.call(CERTMANAGER, "GetCertificateMap", {"name": cert_map.name}) == cert_map
    maps = await door.call(CERTMANAGER, "ListCertificateMaps", {"parent": PARENT})
    assert list(maps.certificate_maps) == [cert_map]
    await door.made(
        CERTMANAGER,
        "UpdateCertificateMap",
        {"certificate_map": {"name": cert_map.name, "description": "d"}},
    )

    entries = []
    for entry_id, match in (("e-a", {"hostname": "a.example.com"}), ("e-p", {"matcher": 1})):
        entries.append(
            await door.made(
                CERTMANAGER,
                "CreateCertificateMapEntry",
                {
                    "parent": cert_map.name,
                    "certificate_map_entry_id": entry_id,
                    "certificate_map_entry": {"certificates": [cert.name], **match},
                },
            )
        )
    by_host, primary = entries
    assert (by_host.hostname, by_host.matcher) == ("a.example.com", 0)
    assert (primary.hostname, primary.matcher) == ("", 1)
    got = await door.call(CERTMANAGER, "GetCertificateMapEntry", {"name": by_host.name})
    assert got == by_host
    found = await door.call(CERTMANAGER, "ListCertificateMapEntries", {"parent": cert_map.name})
    assert list(found.certificate_map_entries) == entries
    described = await door.made(
        CERTMANAGER,
        "UpdateCertificateMapEntry",
        {"certificate_map_entry": {"name": by_host.name, "description": "d"}},
    )
    assert (described.description, described.hostname) == ("d", "a.example.com")

    for entry in entries:
        await door.removed(CERTMANAGER, "DeleteCertificateMapEntry", entry.name)
    await door.removed(CERTMANAGER, "DeleteCertificateMap", cert_map.name)
    for item in (cert, managed):
        await door.removed(CERTMANAGER, "DeleteCertificate", item.name)


@pytest.mark.parametrize(
    ("resource", "plural", "field", "body"),
    [
        ("DnsAuthorization", "DnsAuthorizations", "dns_authorization", {"domain": "example.com"}),
        (
            "CertificateIssuanceConfig",
            "CertificateIssuanceConfigs",
            "certificate_issuance_config",
            {
                "key_algorithm": 1,
                "lifetime": {"seconds": 2592000},
                "rotation_window_percentage": 50,
            },
        ),
        (
            "TrustConfig",
            "TrustConfigs",
            "trust_config",
            {"trust_stores": [{"trust_anchors": [{"pem_certificate": ca_pem("root")}]}]},
        ),
    ],
)
async def test_authorizations_and_configs_are_made_read_changed_and_removed(
    door: Door, resource: str, plural: str, field: str, body: dict[str, Any]
) -> None:
    made = await door.made(
        CERTMANAGER, f"Create{resource}", {"parent": PARENT, f"{field}_id": "x-a", field: body}
    )
    assert made.name.endswith("/x-a")
    assert await door.call(CERTMANAGER, f"Get{resource}", {"name": made.name}) == made
    listed = await door.call(CERTMANAGER, f"List{plural}", {"parent": PARENT})
    assert list(getattr(listed, f"{field}s")) == [made]
    changed = await door.made(
        CERTMANAGER, f"Update{resource}", {field: {"name": made.name, "description": "d"}}
    )
    assert changed.description == "d"
    await door.removed(CERTMANAGER, f"Delete{resource}", made.name)
    assert not getattr(
        await door.call(CERTMANAGER, f"List{plural}", {"parent": PARENT}), f"{field}s"
    )


async def test_the_rest_door_reads_the_operation_made_over_grpc_by_the_same_name(
    door: Door,
) -> None:
    operation = await door.call(APIGATEWAY, "CreateApi", {"parent": PARENT, "api_id": "api-a"})
    read = await door.google.send(GATEWAY_AUD, "GET", f"/v1/{operation.name}")
    assert read.status_code == 200, read.text
    assert read.json()["name"] == operation.name
    assert read.json()["done"] is True


@pytest.mark.parametrize("token", [None, "not-a-token", "a.b.c"])
async def test_a_refused_sign_in_has_the_status_the_rest_door_names(
    door: Door, token: str | None
) -> None:
    headers = {} if token is None else {"authorization": f"Bearer {token}"}
    rest = await door.google.http.get(f"{GATEWAY}/apis", headers=headers)
    assert rest.status_code == 401
    code = await door.refusal(APIGATEWAY, "ListApis", {"parent": PARENT}, tuple(headers.items()))
    assert code.name == rest.json()["error"]["status"] == "UNAUTHENTICATED"


@pytest.mark.parametrize(
    ("service", "method", "name"),
    [
        (APIGATEWAY, "GetGateway", f"{PARENT}/gateways/none"),
        (CERTMANAGER, "GetCertificate", f"{PARENT}/certificates/none"),
        (APIGATEWAY, "GetApi", "not/a/name"),
    ],
)
async def test_an_unknown_name_is_not_found(
    door: Door, service: str, method: str, name: str
) -> None:
    assert await door.refusal(service, method, {"name": name}) == grpc.StatusCode.NOT_FOUND


@pytest.mark.parametrize(
    ("service", "method", "switch"),
    [
        (APIGATEWAY, "ListApis", "GOOGLE_NETWORK_GATEWAYS_ENABLED"),
        (CERTMANAGER, "ListCertificates", "GOOGLE_NETWORK_CERTIFICATES_ENABLED"),
    ],
)
async def test_a_switched_off_service_is_unimplemented(
    door: Door, monkeypatch: pytest.MonkeyPatch, service: str, method: str, switch: str
) -> None:
    monkeypatch.setenv(switch, "false")
    google_network_settings.cache_clear()
    code = await door.refusal(service, method, {"parent": PARENT})
    assert code == grpc.StatusCode.UNIMPLEMENTED
