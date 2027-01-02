"""Elastic Load Balancing (application load balancers) in its Query protocol: form posts to `/`,
answered in XML. The operations are in amazon_lb_ops.py (balancers, listeners, rules and tags)
and amazon_lb_groups.py (target groups, targets and attributes). What is not served, with the
reason, is in REFUSED below. The routing of a changed balancer is read after its call commits.
"""

from collections.abc import Awaitable, Callable, Mapping
from typing import Any
from xml.sax.saxutils import escape

from starlette.responses import Response

from app.cloud.call import Call, Refused
from app.cloud.network import amazon_common
from app.cloud.network.amazon_common import OFF_BALANCERS, Ask, require, signed
from app.cloud.network.amazon_lb_groups import HANDLERS as GROUP_HANDLERS
from app.cloud.network.amazon_lb_ops import HANDLERS as OPS_HANDLERS
from app.cloud.network.amazon_lb_rules import HANDLERS as RULE_HANDLERS
from app.cloud.topics import amazon_form

NAMESPACE = "http://elasticloadbalancing.amazonaws.com/doc/2015-12-01/"
SERVICE = "elasticloadbalancing"
Handler = Callable[[Ask], Awaitable[dict[str, Any] | None]]
HTTPS = "Only HTTP listeners and target groups are served here: HTTPS and TCP are not."
REFUSED: dict[str, str] = {
    "AddListenerCertificates": "Listener certificates are not served here: HTTPS is not served.",
    "RemoveListenerCertificates": "Listener certificates are not served here: HTTPS is not served.",
    "DescribeListenerCertificates": "Listener certificates are not served here.",
    "DescribeSSLPolicies": "SSL policies are not served here: HTTPS is not served.",
    "AddTrustStoreRevocations": "Trust stores are not served here: mutual TLS is not served.",
    "CreateTrustStore": "Trust stores are not served here: mutual TLS is not served.",
    "DeleteSharedTrustStoreAssociation": "Trust stores are not served here.",
    "DeleteTrustStore": "Trust stores are not served here.",
    "DescribeTrustStoreAssociations": "Trust stores are not served here.",
    "DescribeTrustStoreRevocations": "Trust stores are not served here.",
    "DescribeTrustStores": "Trust stores are not served here.",
    "GetTrustStoreCaCertificatesBundle": "Trust stores are not served here.",
    "GetTrustStoreRevocationContent": "Trust stores are not served here.",
    "ModifyTrustStore": "Trust stores are not served here.",
    "RemoveTrustStoreRevocations": "Trust stores are not served here.",
    "DescribeCapacityReservation": "Capacity reservations are not served here.",
    "ModifyCapacityReservation": "Capacity reservations are not served here.",
    "ModifyIpPools": "IP address pools are not served here.",
    "SetIpAddressType": "Only the IPv4 address type is served here.",
    "SetSecurityGroups": "Security groups are recorded only; this server has no network to check.",
    "SetSubnets": "Subnets are recorded only; this server has no network to place a balancer in.",
    "GetResourcePolicy": "Resource policies are not served here.",
    "DescribeListenerAttributes": "Listener attributes are not served here.",
    "ModifyListenerAttributes": "Listener attributes are not served here.",
}


def _xml(value: Any) -> str:
    """One value as XML. A dict is a set of elements, a list is a set of `member` elements."""
    if isinstance(value, dict):
        return "".join(_element(key, item) for key, item in value.items())
    if isinstance(value, list):
        return "".join(f"<member>{_xml(item)}</member>" for item in value)
    if isinstance(value, bool):
        return "true" if value else "false"
    return escape(str(value))


def _element(name: str, value: Any) -> str:
    if value is None:
        return ""
    return f"<{name}>{_xml(value)}</{name}>"


def answer_xml(action: str, result: dict[str, Any] | None, request_id: str) -> str:
    inner = "".join(_element(key, value) for key, value in (result or {}).items())
    metadata = f"<ResponseMetadata><RequestId>{request_id}</RequestId></ResponseMetadata>"
    return (
        f'<?xml version="1.0"?><{action}Response xmlns="{NAMESPACE}">'
        f"<{action}Result>{inner}</{action}Result>{metadata}</{action}Response>"
    )


def render(refused: Refused, request_id: str) -> Response:
    fault = "Receiver" if refused.status >= 500 else "Sender"
    body = (
        f'<?xml version="1.0"?><ErrorResponse xmlns="{NAMESPACE}">'
        f"<Error><Type>{fault}</Type><Code>{escape(refused.code)}</Code>"
        f"<Message>{escape(refused.message)}</Message></Error>"
        f"<RequestId>{request_id}</RequestId></ErrorResponse>"
    )
    return Response(body, refused.status, media_type="text/xml")


def matches(raw_path: str, query: str, headers: Mapping[str, str]) -> bool:
    return raw_path == "/" and _scope(headers) == SERVICE


def _scope(headers: Mapping[str, str]) -> str | None:
    """The service named in a SigV4 credential scope, such as `elasticloadbalancing`."""
    found = headers.get("authorization", "")
    if "Credential=" not in found:
        return None
    scope = found.split("Credential=", 1)[1].split(",", 1)[0].split("/")
    return scope[3] if len(scope) >= 5 else None


async def answer(call: Call) -> Response:
    """A signed Query call of the balancers: the signature first, then the switch, then the
    operation. Routes are refreshed after each call, so the proxy sees the change."""
    caller = await signed(call, SERVICE)
    require(amazon_common.net().network_balancers_enabled, OFF_BALANCERS)
    request = call.request
    source = request.body.decode("latin-1") if request.method == "POST" else request.query
    action, params = amazon_form.decode(source)
    if action in REFUSED:
        raise Refused("OperationNotPermitted", REFUSED[action], 400)
    handler = OPS_HANDLERS.get(action) or RULE_HANDLERS.get(action) or GROUP_HANDLERS.get(action)
    if handler is None:
        raise Refused("InvalidAction", f"{escape(action)} is not an operation of this service.")
    result = await handler(Ask(call, caller, params))
    return Response(answer_xml(action, result, request.request_id), media_type="text/xml")
