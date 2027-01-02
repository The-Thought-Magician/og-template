"""The Azure Resource Manager calls of the network part: Azure DNS zones and record sets, API
Management services with their APIs and operations, Application Gateways, and App Service
certificate orders.

A call is claimed by its first path part: every ARM path starts with `subscriptions` or
`providers`, and no other cloud's call does. The bearer token is our own, for the resource
manager audience, and it is checked before anything else.
"""

from collections.abc import Mapping

from starlette.responses import Response

from app.cloud import auth
from app.cloud.call import Call, Refused
from app.cloud.network import azure_apim, azure_appgw, azure_arm, azure_certs, azure_dns

# The resource providers this part runs. Other ARM calls belong to the parts that run them.
ARM_NAMESPACES = frozenset(
    {"microsoft.network", "microsoft.apimanagement", "microsoft.certificateregistration"}
)
NOT_BUILT = "This call is not built on this server, so it is refused."
INTERNAL = Refused("InternalServerError", "The server failed. Try again.", 500)
STORE = Refused("InvalidRequestContent", "A value holds a character that cannot be stored.", 400)
CONFLICT = Refused(
    "Conflict",
    "The change conflicts with another one made at the same time. Try again.",
    409,
)


def matches(raw_path: str, query: str, headers: Mapping[str, str]) -> bool:
    """Whether the path is an ARM path. The query and the headers do not decide it."""
    route = azure_arm.parse(raw_path)
    return route is not None and route.namespace in ARM_NAMESPACES


async def answer(call: Call) -> Response:
    """Answers one ARM call. Raises Refused for the ones this server does not run."""
    route = azure_arm.parse(call.request.raw_path)
    assert route is not None, "claims() lets only ARM paths here"
    # Raises Refused with 401 when the token is missing, wrong, or for another resource.
    caller = await azure_arm.caller_of(call)
    query = azure_arm.parse_query(call)
    match route.namespace:
        case "microsoft.network":
            return await _network(call, caller, route, query)
        case "microsoft.apimanagement":
            return await azure_apim.run(call, caller, route, query)
        case _:
            # matches() admits only these three namespaces, so this one is the certificates.
            return await azure_certs.run(call, caller, route, query)


async def _network(
    call: Call, caller: auth.Caller, route: azure_arm.Route, query: dict[str, str]
) -> Response:
    """The Microsoft.Network types the part runs. Load balancers and public addresses are not."""
    match route.kind:
        case "dnszones":
            return await azure_dns.run(call, caller, route, query)
        case "applicationgateways":
            return await azure_appgw.run(call, caller, route, query)
    raise Refused("NotSupported", NOT_BUILT, 400)


def render(refused: Refused, request_id: str) -> Response:
    """The refusal in the shape Azure's Resource Manager answers with."""
    return azure_arm.render(refused, request_id)
