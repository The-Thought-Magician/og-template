"""Amazon EC2 virtual machines: the query form in, EC2's XML out, signed for the ec2 service.

A call is a form post to `/` whose signature's credential scope ends in `/ec2/aws4_request`.
The operations are in amazon_containers_ec2_ops.py. Every action of EC2 that is not served here is
refused by name in amazon_containers_ec2_refused.py, and a name EC2 does not have is an
InvalidAction.
"""

import re
from collections.abc import Awaitable, Callable, Mapping

from starlette.responses import Response

from app.cloud import auth
from app.cloud.call import Call, Refused
from app.cloud.compute.amazon_containers_common import Ask, Body, current_driver
from app.cloud.compute.amazon_containers_ec2_names import EC2_ACTIONS
from app.cloud.compute.amazon_containers_ec2_ops import (
    create_tags,
    delete_tags,
    describe_instances,
    describe_tags,
    reboot_instances,
    run_instances,
    start_instances,
    stop_instances,
    terminate_instances,
)
from app.cloud.compute.amazon_containers_ec2_refused import refusal
from app.cloud.compute.amazon_containers_ec2_xml import answer_xml, error_xml, parse_form, text_of

VERSION = "2016-11-15"
EC2_SCOPE = re.compile(r"Credential=[^/,]+/[^/,]+/[^/,]+/ec2/aws4_request")
INTERNAL = Refused("InternalError", "The server failed. Try again.", 500)
STORE = Refused("InvalidParameterValue", "A value holds a character that cannot be stored.", 400)
# The fields of the form that name the call, rather than its parameters.
NAMING = frozenset({"Action", "Version"})
Handler = Callable[[Ask], Awaitable[Body]]

OPERATIONS: dict[str, Handler] = {
    "RunInstances": run_instances,
    "DescribeInstances": describe_instances,
    "StopInstances": stop_instances,
    "StartInstances": start_instances,
    "RebootInstances": reboot_instances,
    "TerminateInstances": terminate_instances,
    "CreateTags": create_tags,
    "DeleteTags": delete_tags,
    "DescribeTags": describe_tags,
}


def matches(raw_path: str, query: str, headers: Mapping[str, str]) -> bool:
    if raw_path != "/":
        return False
    return EC2_SCOPE.search(headers.get("authorization", "")) is not None


async def answer(call: Call) -> Response:
    caller = await auth.amazon_caller(call, "ec2")
    tree = parse_form(call.request.body.decode("utf-8", "replace"))
    action = text_of(tree, "Action") or ""
    if text_of(tree, "Version") not in (None, VERSION):
        raise Refused(
            "InvalidParameterValue", "This EC2 API version is not served on this machine.", 400
        )
    if action not in EC2_ACTIONS:
        raise Refused("InvalidAction", "This EC2 action does not exist.", 400)
    handler = OPERATIONS.get(action)
    if handler is None:
        raise refusal(action)
    params = {key: value for key, value in tree.items() if key not in NAMING}
    body = await handler(Ask(call, caller, params, current_driver()))
    return Response(answer_xml(action, body, call.request.request_id), media_type="text/xml")


def render(refused: Refused, request_id: str) -> Response:
    return Response(
        error_xml(refused.code, refused.message, request_id), refused.status, media_type="text/xml"
    )
