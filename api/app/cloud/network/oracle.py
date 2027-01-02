"""Oracle Cloud's network calls: API Gateway, Load Balancing, DNS and Certificates Management. The
request decides the service by its path: `/20190501/` is API Gateway, `/20170115/` is Load
Balancing, `/20180115/` is DNS and `/20210224/` is Certificates Management. Every call is signed
(`auth.oracle_caller`), and the error shape is the one of the other Oracle parts.

Each address is one route: its method, its pattern and its handler. An address of an operation that
is not built answers with a refusal that names it, and an address that Oracle does not have answers
NotFound, as Oracle does. `answer` is the one entry point; `render` shapes a refusal."""

import json
import re
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from urllib.parse import parse_qsl

from starlette.responses import Response

from app.cloud import auth
from app.cloud.call import Call, Refused
from app.cloud.network import oracle_balancers as balancers
from app.cloud.network import oracle_certs as certs
from app.cloud.network import oracle_dns as dns
from app.cloud.network import oracle_gateways as gateways
from app.cloud.network import oracle_records as records
from app.cloud.network import oracle_sets as sets
from app.cloud.network import oracle_work as work
from app.cloud.network.oracle_common import not_built
from app.cloud.topics.oracle_shape import Req, args_of, decode_json, invalid

GATEWAY = "/20190501"
BALANCER = "/20170115"
DNS = "/20180115"
CERTS = "/20210224"
ROOTS = (f"{GATEWAY}/", f"{BALANCER}/", f"{DNS}/", f"{CERTS}/")
INTERNAL = Refused("InternalServerError", "The server failed. Try again.", 500)
STORE = Refused("InvalidParameter", "A value holds a character that cannot be stored.", 400)
CONFLICT = Refused(
    "Conflict",
    "The change conflicts with another one made at the same time. Try again.",
    409,
)
Handler = Callable[[Req], Awaitable[Response]]
LB = "/loadBalancers/{loadBalancerId}"
GW = "/gateways/{gatewayId}"
DEP = "/deployments/{deploymentId}"
ZONE = "/zones/{zoneNameOrId}"
CERT = "/certificates/{certificateId}"


@dataclass(frozen=True)
class Route:
    method: str
    pattern: re.Pattern[str]
    handler: Handler


def _route(method: str, template: str, handler: Handler) -> Route:
    """`{name}` in the template is one path part; every other character is itself."""
    regex = ""
    for part in re.split(r"(\{\w+\})", template):
        if part.startswith("{") and part.endswith("}"):
            regex += f"(?P<{part[1:-1]}>[^/]+)"
        else:
            regex += re.escape(part)
    return Route(method, re.compile(regex), handler)


def _refused(method: str, template: str, sentence: str) -> Route:
    """An address of an operation that this server does not build: the refusal, by name."""

    async def handler(req: Req) -> Response:
        raise not_built(sentence)

    return _route(method, template, handler)


BUILT: tuple[Route, ...] = (
    # API Gateway: gateways, deployments and their work requests.
    _route("POST", f"{GATEWAY}/gateways", gateways.create_gateway),
    _route("GET", f"{GATEWAY}/gateways", gateways.list_gateways),
    _route("GET", f"{GATEWAY}{GW}", gateways.get_gateway),
    _route("PUT", f"{GATEWAY}{GW}", gateways.update_gateway),
    _route("DELETE", f"{GATEWAY}{GW}", gateways.delete_gateway),
    _route("POST", f"{GATEWAY}{GW}/actions/changeCompartment", gateways.change_gateway_compartment),
    _route("POST", f"{GATEWAY}{GW}/actions/addLock", gateways.gateway_lock),
    _route("POST", f"{GATEWAY}{GW}/actions/removeLock", gateways.gateway_lock),
    _route("POST", f"{GATEWAY}/deployments", gateways.create_deployment),
    _route("GET", f"{GATEWAY}/deployments", gateways.list_deployments),
    _route("GET", f"{GATEWAY}{DEP}", gateways.get_deployment),
    _route("PUT", f"{GATEWAY}{DEP}", gateways.update_deployment),
    _route("DELETE", f"{GATEWAY}{DEP}", gateways.delete_deployment),
    _route(
        "POST", f"{GATEWAY}{DEP}/actions/changeCompartment", gateways.change_deployment_compartment
    ),
    _route("POST", f"{GATEWAY}{DEP}/actions/addLock", gateways.deployment_lock),
    _route("POST", f"{GATEWAY}{DEP}/actions/removeLock", gateways.deployment_lock),
    _route("GET", f"{GATEWAY}/workRequests", work.list_work_requests),
    _route("GET", f"{GATEWAY}/workRequests/{{workRequestId}}", work.get_work_request),
    _route("DELETE", f"{GATEWAY}/workRequests/{{workRequestId}}", work.cancel_work_request),
    _route("GET", f"{GATEWAY}/workRequests/{{workRequestId}}/logs", work.list_logs),
    _route("GET", f"{GATEWAY}/workRequests/{{workRequestId}}/errors", work.list_errors),
    # Load Balancing: balancers, listeners, hostnames, backend sets and backends.
    _route("POST", f"{BALANCER}/loadBalancers", balancers.create_load_balancer),
    _route("GET", f"{BALANCER}/loadBalancers", balancers.list_load_balancers),
    _route("GET", f"{BALANCER}{LB}", balancers.get_load_balancer),
    _route("PUT", f"{BALANCER}{LB}", balancers.update_load_balancer),
    _route("DELETE", f"{BALANCER}{LB}", balancers.delete_load_balancer),
    _route(
        "POST",
        f"{BALANCER}{LB}/actions/changeCompartment",
        balancers.change_load_balancer_compartment,
    ),
    _route("PUT", f"{BALANCER}{LB}/updateShape", balancers.update_shape),
    _route("POST", f"{BALANCER}{LB}/listeners", balancers.create_listener),
    _route("PUT", f"{BALANCER}{LB}/listeners/{{listenerName}}", balancers.update_listener),
    _route("DELETE", f"{BALANCER}{LB}/listeners/{{listenerName}}", balancers.delete_listener),
    _route("POST", f"{BALANCER}{LB}/hostnames", balancers.create_hostname),
    _route("GET", f"{BALANCER}{LB}/hostnames", balancers.list_hostnames),
    _route("GET", f"{BALANCER}{LB}/hostnames/{{name}}", balancers.get_hostname),
    _route("PUT", f"{BALANCER}{LB}/hostnames/{{name}}", balancers.update_hostname),
    _route("DELETE", f"{BALANCER}{LB}/hostnames/{{name}}", balancers.delete_hostname),
    _route("POST", f"{BALANCER}{LB}/backendSets", sets.create_backend_set),
    _route("GET", f"{BALANCER}{LB}/backendSets", sets.list_backend_sets),
    _route("GET", f"{BALANCER}{LB}/backendSets/{{backendSetName}}", sets.get_backend_set),
    _route("PUT", f"{BALANCER}{LB}/backendSets/{{backendSetName}}", sets.update_backend_set),
    _route("DELETE", f"{BALANCER}{LB}/backendSets/{{backendSetName}}", sets.delete_backend_set),
    _route(
        "GET",
        f"{BALANCER}{LB}/backendSets/{{backendSetName}}/healthChecker",
        sets.get_health_checker,
    ),
    _route(
        "PUT",
        f"{BALANCER}{LB}/backendSets/{{backendSetName}}/healthChecker",
        sets.update_health_checker,
    ),
    _route("POST", f"{BALANCER}{LB}/backendSets/{{backendSetName}}/backends", sets.create_backend),
    _route("GET", f"{BALANCER}{LB}/backendSets/{{backendSetName}}/backends", sets.list_backends),
    _route(
        "GET",
        f"{BALANCER}{LB}/backendSets/{{backendSetName}}/backends/{{backendName}}",
        sets.get_backend,
    ),
    _route(
        "PUT",
        f"{BALANCER}{LB}/backendSets/{{backendSetName}}/backends/{{backendName}}",
        sets.update_backend,
    ),
    _route(
        "DELETE",
        f"{BALANCER}{LB}/backendSets/{{backendSetName}}/backends/{{backendName}}",
        sets.delete_backend,
    ),
    _route("GET", f"{BALANCER}/loadBalancerWorkRequests", work.list_balancer_work_requests),
    _route(
        "GET",
        f"{BALANCER}/loadBalancerWorkRequests/{{workRequestId}}",
        work.get_balancer_work_request,
    ),
    _route("GET", f"{BALANCER}{LB}/workRequests", work.list_balancer_work_requests),
    # DNS: zones and record sets.
    _route("POST", f"{DNS}/zones", dns.create_zone),
    _route("GET", f"{DNS}/zones", dns.list_zones),
    _route("GET", f"{DNS}{ZONE}", dns.get_zone),
    _route("PUT", f"{DNS}{ZONE}", dns.update_zone),
    _route("DELETE", f"{DNS}{ZONE}", dns.delete_zone),
    _route("POST", f"{DNS}{ZONE}/actions/changeCompartment", dns.change_zone_compartment),
    _route("GET", f"{DNS}{ZONE}/content", dns.zone_content),
    _route("POST", f"{DNS}/actions/createZoneFromZoneFile", dns.zone_from_file),
    _route("GET", f"{DNS}{ZONE}/records", records.get_zone_records),
    _route("PUT", f"{DNS}{ZONE}/records", records.update_zone_records),
    _route("PATCH", f"{DNS}{ZONE}/records", records.patch_zone),
    _route("GET", f"{DNS}{ZONE}/records/{{domain}}", records.get_domain_records),
    _route("PUT", f"{DNS}{ZONE}/records/{{domain}}", records.update_domain_records),
    _route("PATCH", f"{DNS}{ZONE}/records/{{domain}}", records.patch_domain),
    _route("DELETE", f"{DNS}{ZONE}/records/{{domain}}", records.delete_zone_records),
    _route("GET", f"{DNS}{ZONE}/records/{{domain}}/{{rtype}}", records.get_rrset),
    _route("PUT", f"{DNS}{ZONE}/records/{{domain}}/{{rtype}}", records.update_rrset),
    _route("PATCH", f"{DNS}{ZONE}/records/{{domain}}/{{rtype}}", records.patch_rrset),
    _route("DELETE", f"{DNS}{ZONE}/records/{{domain}}/{{rtype}}", records.delete_rrset),
    # Certificates Management: certificates and their one version.
    _route("POST", f"{CERTS}/certificates", certs.create_certificate),
    _route("GET", f"{CERTS}/certificates", certs.list_certificates),
    _route("GET", f"{CERTS}{CERT}", certs.get_certificate),
    _route("PUT", f"{CERTS}{CERT}", certs.update_certificate),
    _route(
        "POST", f"{CERTS}{CERT}/actions/changeCompartment", certs.change_certificate_compartment
    ),
    _route("POST", f"{CERTS}{CERT}/actions/scheduleDeletion", certs.schedule_deletion),
    _route("POST", f"{CERTS}{CERT}/actions/cancelDeletion", certs.cancel_deletion),
    _route("GET", f"{CERTS}{CERT}/versions", certs.list_versions),
    _route("GET", f"{CERTS}{CERT}/version/{{versionNumber}}", certs.get_version),
)

REFUSED: tuple[Route, ...] = (
    _refused("GET", f"{BALANCER}{LB}/certificates", "Load balancer certificates"),
    _refused("POST", f"{BALANCER}{LB}/certificates", "Load balancer certificates"),
    _refused(
        "DELETE",
        f"{BALANCER}{LB}/certificates/{{certificateName}}",
        "Load balancer certificates",
    ),
    _refused("GET", f"{BALANCER}{LB}/sslCipherSuites/{{name}}", "SSL cipher suites"),
    _refused("PUT", f"{BALANCER}{LB}/sslCipherSuites/{{name}}", "SSL cipher suites"),
    _refused("DELETE", f"{BALANCER}{LB}/sslCipherSuites/{{name}}", "SSL cipher suites"),
    _refused("POST", f"{BALANCER}{LB}/sslCipherSuites", "SSL cipher suites"),
    _refused("GET", f"{BALANCER}{LB}/sslCipherSuites", "SSL cipher suites"),
    _refused("GET", f"{BALANCER}{LB}/health", "Load balancer health reports"),
    _refused("GET", f"{BALANCER}/loadBalancerHealths", "Load balancer health reports"),
    _refused("GET", f"{BALANCER}{LB}/backendSets/{{backendSetName}}/health", "Backend set health"),
    _refused(
        "GET",
        f"{BALANCER}{LB}/backendSets/{{backendSetName}}/backends/{{backendName}}/health",
        "Backend health",
    ),
    _refused("GET", f"{BALANCER}{LB}/icmpConfig", "ICMP settings"),
    _refused("PUT", f"{BALANCER}{LB}/icmpConfig", "ICMP settings"),
    _refused("PUT", f"{BALANCER}{LB}/networkSecurityGroups", "Network security groups"),
    _refused("GET", f"{BALANCER}{LB}/listeners/{{listenerName}}/rules", "Listener rules"),
    _refused("GET", f"{BALANCER}{LB}/ruleSets", "Rule sets"),
    _refused("POST", f"{BALANCER}{LB}/ruleSets", "Rule sets"),
    _refused("GET", f"{BALANCER}{LB}/ruleSets/{{ruleSetName}}", "Rule sets"),
    _refused("PUT", f"{BALANCER}{LB}/ruleSets/{{ruleSetName}}", "Rule sets"),
    _refused("DELETE", f"{BALANCER}{LB}/ruleSets/{{ruleSetName}}", "Rule sets"),
    _refused("GET", f"{BALANCER}{LB}/pathRouteSets", "Path route sets"),
    _refused("POST", f"{BALANCER}{LB}/pathRouteSets", "Path route sets"),
    _refused("GET", f"{BALANCER}{LB}/pathRouteSets/{{pathRouteSetName}}", "Path route sets"),
    _refused("PUT", f"{BALANCER}{LB}/pathRouteSets/{{pathRouteSetName}}", "Path route sets"),
    _refused("DELETE", f"{BALANCER}{LB}/pathRouteSets/{{pathRouteSetName}}", "Path route sets"),
    _refused("GET", f"{BALANCER}{LB}/routingPolicies", "Routing policies"),
    _refused("POST", f"{BALANCER}{LB}/routingPolicies", "Routing policies"),
    _refused("GET", f"{BALANCER}{LB}/routingPolicies/{{routingPolicyName}}", "Routing policies"),
    _refused("PUT", f"{BALANCER}{LB}/routingPolicies/{{routingPolicyName}}", "Routing policies"),
    _refused("DELETE", f"{BALANCER}{LB}/routingPolicies/{{routingPolicyName}}", "Routing policies"),
    _refused("GET", f"{BALANCER}/loadBalancerPolicies", "The policy list"),
    _refused("GET", f"{BALANCER}/loadBalancerProtocols", "The protocol list"),
    _refused("GET", f"{BALANCER}/loadBalancerShapes", "The shape list"),
    _refused("POST", f"{DNS}{ZONE}/actions/promoteDnssecKeyVersion", "DNSSEC"),
    _refused("POST", f"{DNS}{ZONE}/actions/stageDnssecKeyVersion", "DNSSEC"),
    _refused("GET", f"{DNS}/zoneTransferServers", "Zone transfer servers"),
    _refused("GET", f"{DNS}/tsigKeys", "TSIG keys"),
    _refused("POST", f"{DNS}/tsigKeys", "TSIG keys"),
    _refused("GET", f"{DNS}/views", "Views"),
    _refused("POST", f"{DNS}/views", "Views"),
    _refused("GET", f"{DNS}/steeringPolicies", "Steering policies"),
    _refused("POST", f"{DNS}/steeringPolicies", "Steering policies"),
    _refused("GET", f"{DNS}/steeringPolicyAttachments", "Steering policy attachments"),
    _refused("POST", f"{DNS}/steeringPolicyAttachments", "Steering policy attachments"),
    _refused("GET", f"{DNS}/resolvers", "Resolvers"),
    _refused("POST", f"{DNS}/resolvers", "Resolvers"),
    _refused("POST", f"{CERTS}/certificateAuthorities", "Certificate authorities"),
    _refused("GET", f"{CERTS}/certificateAuthorities", "Certificate authorities"),
    _refused(
        "GET",
        f"{CERTS}/certificateAuthorities/{{certificateAuthorityId}}",
        "Certificate authorities",
    ),
    _refused(
        "PUT",
        f"{CERTS}/certificateAuthorities/{{certificateAuthorityId}}",
        "Certificate authorities",
    ),
    _refused("POST", f"{CERTS}/caBundles", "CA bundles"),
    _refused("GET", f"{CERTS}/caBundles", "CA bundles"),
    _refused("GET", f"{CERTS}/associations", "Certificate associations"),
    _refused(
        "POST",
        f"{CERTS}{CERT}/version/{{versionNumber}}/actions/scheduleDeletion",
        "Version deletion",
    ),
    _refused(
        "POST",
        f"{CERTS}{CERT}/version/{{versionNumber}}/actions/cancelDeletion",
        "Version deletion",
    ),
    _refused("POST", f"{CERTS}{CERT}/version/{{versionNumber}}/actions/revoke", "Revocation"),
)  # fmt: skip

ROUTES: tuple[Route, ...] = BUILT + REFUSED


def matches(raw_path: str, query: str, headers: Mapping[str, str]) -> bool:
    return raw_path.startswith(ROOTS)


def _query(text: str) -> dict[str, str]:
    found: dict[str, str] = {}
    for name, value in parse_qsl(text, keep_blank_values=True):
        if name in found:
            raise invalid("A query parameter is repeated.")
        found[name] = value
    return found


async def answer(call: Call) -> Response:
    request = call.request
    other_method = False
    for route in ROUTES:
        match = route.pattern.fullmatch(request.raw_path)
        if match is None:
            continue
        if route.method != request.method:
            other_method = True
            continue
        who = await auth.oracle_caller(call)
        req = Req(
            call,
            who,
            args_of(match.groupdict()),
            _query(request.query),
            decode_json(request.body),
        )
        return await route.handler(req)
    if other_method:
        raise Refused("MethodNotAllowed", "This method is not allowed on this address.", 405)
    raise Refused("NotFound", "There is no such operation.", 404)


def render(refused: Refused, request_id: str) -> Response:
    body = {"code": refused.code, "message": refused.message}
    return Response(
        json.dumps(body),
        refused.status,
        headers={"opc-request-id": request_id},
        media_type="application/json",
    )
