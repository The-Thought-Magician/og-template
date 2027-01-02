"""The user delegation key of Queue Storage: a key that signs a SAS for a caller with a bearer
token from our Entra address. The key is not stored: its value is made again from its own fields
when a SAS that uses it is checked (see storage_auth), so nothing needs to be kept or revoked.
"""

import base64
from datetime import UTC, datetime
from xml.sax.saxutils import escape

from starlette.responses import Response

from app.cloud import auth
from app.cloud.auth import Caller
from app.cloud.call import Call, Refused
from app.cloud.topics import azure_xml, storage_auth
from app.cloud.topics.azure_params import DECLARATION, VERSION, xml_response

STAMP = "%Y-%m-%dT%H:%M:%SZ"
SERVICE = "q"
BAD_KEY = "InvalidXmlNodeValue"


def _stamp(when: datetime) -> str:
    return when.astimezone(UTC).strftime(STAMP)


def _when(text: str, what: str) -> datetime:
    try:
        return datetime.strptime(text.strip(), STAMP).replace(tzinfo=UTC)
    except ValueError:
        message = f"The {what} is not a date in the form 2027-01-01T00:00:00Z."
        raise Refused(BAD_KEY, message, 400) from None


async def issue(call: Call, caller: Caller) -> Response:
    """Answers POST ?restype=service&comp=userdelegationkey. Needs a bearer token: a Shared Key
    or a SAS caller is refused, as Azure refuses them."""
    if caller.cloud != "azure":
        raise Refused(
            "AuthenticationFailed",
            "A user delegation key needs a bearer token from the Microsoft login.",
            403,
        )
    node = azure_xml.parse(call.request.body, "KeyInfo")
    if node is None:
        raise Refused("MissingRequiredXmlNode", "The KeyInfo body is required.", 400)
    expiry = _when(azure_xml.value_of(azure_xml.required(node, "Expiry")), "Expiry")
    start_node = node.find("Start")
    start = _when(azure_xml.value_of(start_node), "Start") if start_node is not None else call.now
    if not call.now < expiry or not start < expiry:
        raise Refused(BAD_KEY, "The key must end after it starts, and after now.", 400)
    if expiry - start > storage_auth.DELEGATION_MAX:
        raise Refused(BAD_KEY, "A user delegation key may last at most 7 days.", 400)
    fields = {
        "skoid": caller.key_id,
        "sktid": auth.azure_tenant(call.settings),
        "skt": _stamp(start),
        "ske": _stamp(expiry),
        "sks": SERVICE,
        "skv": call.request.headers[VERSION],
    }
    value = storage_auth.delegation_value(call.settings, _account(call), fields)
    body = (
        f"{DECLARATION}<UserDelegationKey>"
        f"<SignedOid>{escape(fields['skoid'])}</SignedOid>"
        f"<SignedTid>{escape(fields['sktid'])}</SignedTid>"
        f"<SignedStart>{fields['skt']}</SignedStart>"
        f"<SignedExpiry>{fields['ske']}</SignedExpiry>"
        f"<SignedService>{SERVICE}</SignedService>"
        f"<SignedVersion>{escape(fields['skv'])}</SignedVersion>"
        f"<Value>{base64.b64encode(value).decode()}</Value>"
        "</UserDelegationKey>"
    )
    return xml_response(call, 200, body)


def _account(call: Call) -> str:
    """The account is the first segment of the path, as every storage call has it."""
    segments = [part for part in call.request.raw_path.split("/") if part]
    if not segments:
        raise Refused("InvalidUri", "The address names no storage account.", 400)
    return segments[0]
