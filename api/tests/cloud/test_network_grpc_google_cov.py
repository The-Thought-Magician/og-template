"""The gRPC tables of Google's API Gateway and Certificate Manager: each field has a name, a number
above zero and a type that builds, the numbers of a message are used once, each enum starts at
zero, each method of a service names messages of its package, and the REST call each method means
is one that the REST route tables answer. No server is started."""

import pytest

from app.cloud.network import google, grpc_google
from app.cloud.network import google_path as paths

MESSAGES = sorted(
    (package, name) for package, (table, _) in grpc_google.TABLES.items() for name in table
)
ENUMS = sorted(
    (package, name) for package, (_, enums) in grpc_google.TABLES.items() for name in enums
)
METHODS = [
    (service, method, request, response)
    for service, (_, methods) in grpc_google.SERVICES.items()
    for method, request, response in methods
]


@pytest.mark.parametrize(("package", "name"), MESSAGES)
def test_each_field_of_a_message_is_built_with_its_name_and_a_number_of_its_own(
    package: str, name: str
) -> None:
    fields = grpc_google.TABLES[package][0][name]
    numbers = [number for _, number, _ in fields]
    assert len(numbers) == len(set(numbers)), name
    assert min(numbers) > 0, name
    built = grpc_google.classes()[package][name].DESCRIPTOR
    assert built.full_name == f"{package}.{name}"
    assert {(field.name, field.number) for field in built.fields} == {
        (field_name, number) for field_name, number, _ in fields
    }


@pytest.mark.parametrize(("package", "name"), ENUMS)
def test_each_enum_starts_at_zero_and_uses_each_number_once(package: str, name: str) -> None:
    numbers = [number for _, number in grpc_google.TABLES[package][1][name]]
    assert numbers[0] == 0, name
    assert len(numbers) == len(set(numbers)), name


@pytest.mark.parametrize("service", sorted(grpc_google.SERVICES))
def test_each_service_names_its_proto_and_each_method_once(service: str) -> None:
    proto, methods = grpc_google.SERVICES[service]
    assert proto.startswith(grpc_google.GOOGLEAPIS), service
    names = [method for method, _, _ in methods]
    assert len(names) == len(set(names)), service


@pytest.mark.parametrize(("service", "method", "request_name", "response"), METHODS)
def test_each_method_has_its_messages_and_means_a_rest_call_that_a_route_answers(
    service: str, method: str, request_name: str, response: str
) -> None:
    table = grpc_google.classes()[service.rpartition(".")[0]]
    assert request_name in table
    assert ("Operation" if response == grpc_google.LRO else response) in table
    parent = "projects/p1/locations/global"
    if "Entry" in method or "Entries" in method:
        parent += "/certificateMaps/m"
    if "ApiConfig" in method:
        parent += "/apis/a"
    resource = method.removeprefix("Update")
    field = resource[0].lower() + resource[1:]
    verb, key, _, _ = grpc_google.FORMS[f"/{service}/{method}"]
    collection = {name: last for _, name, _, last in grpc_google.RESOURCES}
    if verb == "PATCH":
        body: dict[str, object] = {field: {"name": f"{parent}/{collection[resource]}/x"}}
    elif key == "parent":
        body = {"parent": parent}
    else:
        named = method.removeprefix("Get").removeprefix("Delete")
        body = {"name": f"{parent}/{collection[named]}/x"}
    http, raw_path, _, _ = grpc_google.form(f"/{service}/{method}", body)
    found = google._service(raw_path)
    assert found is not None, raw_path
    area, _, segments, suffix = found
    hit = paths.find(google._table(area), http, segments, suffix)
    assert hit is not None, f"{http} {raw_path}"
    words = {
        "List": "list",
        "Get": "get",
        "Create": "create",
        "Update": "patch",
        "Delete": "delete",
    }
    assert hit[0].__name__.endswith(next(w for p, w in words.items() if method.startswith(p)))


def test_request_fields_outside_the_address_and_the_body_are_query_values() -> None:
    service = "google.cloud.apigateway.v1.ApiGatewayService"
    assert grpc_google.form(
        f"/{service}/CreateGateway",
        {"parent": "projects/p1/locations/global", "gatewayId": "g", "gateway": {"labels": {}}},
    ) == ("POST", "/v1/projects/p1/locations/global/gateways", "gatewayId=g", {"labels": {}})
    assert grpc_google.form(
        f"/{service}/ListApis",
        {"parent": "projects/p1/locations/global", "pageSize": 2, "orderBy": "name"},
    ) == ("GET", "/v1/projects/p1/locations/global/apis", "pageSize=2&orderBy=name", {})
    assert grpc_google.form(
        f"/{service}/UpdateApi", {"updateMask": "displayName,labels", "api": {"name": "a b"}}
    ) == ("PATCH", "/v1/a%20b", "updateMask=displayName%2Clabels", {"name": "a b"})


@pytest.mark.parametrize(
    ("target", "package", "resource"),
    [
        ("gateways/g", "apigateway", "Gateway"),
        ("apis/a", "apigateway", "Api"),
        ("apis/a/configs/c", "apigateway", "ApiConfig"),
        ("certificates/c", "certificatemanager", "Certificate"),
        ("certificateMaps/m", "certificatemanager", "CertificateMap"),
        ("certificateMaps/m/certificateMapEntries/e", "certificatemanager", "CertificateMapEntry"),
        ("dnsAuthorizations/d", "certificatemanager", "DnsAuthorization"),
        ("certificateIssuanceConfigs/i", "certificatemanager", "CertificateIssuanceConfig"),
        ("trustConfigs/t", "certificatemanager", "TrustConfig"),
    ],
)
def test_an_operation_is_packed_as_the_resource_of_its_targets_collection(
    target: str, package: str, resource: str
) -> None:
    table = grpc_google.classes()[f"google.cloud.{package}.v1"]
    metadata = {"target": f"projects/p1/locations/global/{target}"}
    assert grpc_google.packed_of({"metadata": metadata, "response": {"name": "x"}}) == {
        "metadata": table["OperationMetadata"],
        "response": table[resource],
    }
    assert grpc_google.packed_of({"metadata": metadata, "response": {}}) == {
        "metadata": table["OperationMetadata"]
    }


@pytest.mark.parametrize(
    "reply",
    [
        {},
        {"name": "projects/p1/locations/global/apis/a"},
        {"metadata": {"target": "projects/p1/locations/global/others/o"}, "response": {"a": "b"}},
    ],
)
def test_a_reply_with_no_known_target_has_nothing_to_pack(reply: dict[str, object]) -> None:
    assert grpc_google.packed_of(reply) == {}
