"""Azure Queue Storage: the account, queue and message calls, in Azure's own XML and error shapes.

A call is a bearer call (an Entra token for the storage audience), a Shared Key call
(`Authorization: SharedKey ...`) or a SAS call (`sig` in the query). Key Vault calls use a bearer
token too, but their paths start with `secrets` or `deletedsecrets`, so they stay with the secrets
service.
Service Bus speaks AMQP and is not built here.
"""

from collections.abc import Mapping
from urllib.parse import parse_qsl
from xml.sax.saxutils import escape

from starlette.responses import Response

from app.cloud import auth
from app.cloud.call import Call, Refused
from app.cloud.data.azure_tables import names_table
from app.cloud.topics import azure_queues, azure_service, storage_auth
from app.cloud.topics.azure_params import INT_MAX, VERSION, number

INTERNAL = Refused("InternalError", "The server failed. Try again.", 500)
STORE = Refused("InvalidInput", "A value holds a character that cannot be stored.", 400)
VAULT_FIRST = frozenset({"secrets", "deletedsecrets"})
INVALID_URI = Refused("InvalidUri", "The address names no Queue Storage operation.", 400)


def matches(raw_path: str, query: str, headers: Mapping[str, str]) -> bool:
    # Table Storage calls carry the SDK's dataserviceversion header, and the data service answers
    # them (its Shared Key and signed-link calls would otherwise be refused here first).
    # A delete of a table has no such header, and its path names the table.
    if "dataserviceversion" in headers or names_table(raw_path):
        return False
    if headers.get("authorization", "").startswith("SharedKey "):
        return True
    if auth.bearer(headers) is not None:
        # Other clouds' bearer calls (Google's, Key Vault's) must not be claimed here. Every
        # storage call carries x-ms-version, and Key Vault's paths start with their own names.
        first = raw_path.strip("/").partition("/")[0]
        return VERSION in headers and first not in VAULT_FIRST
    return "sig" in dict(parse_qsl(query, keep_blank_values=True))


async def answer(call: Call) -> Response:
    # Raises Refused when the key or the signature is wrong.
    caller = await storage_auth.caller(call)
    request = call.request
    if VERSION not in request.headers:
        raise Refused("MissingRequiredHeader", "The x-ms-version header is required.", 400)
    query = dict(parse_qsl(request.query, keep_blank_values=True))
    if "timeout" in query:
        number(query, "timeout", 0, INT_MAX, 0)
    parts = [part for part in request.raw_path.split("/") if part][1:]
    if not parts:
        return await azure_service.account(call, caller, query)
    if len(parts) == 1:
        return await azure_queues.queue(call, caller, parts[0], query)
    if parts[1] != "messages" or len(parts) > 3:
        raise INVALID_URI
    if len(parts) == 2:
        return await azure_queues.messages(call, caller, parts[0], query)
    return await azure_queues.message(call, caller, parts[0], parts[2], query)


def render(refused: Refused, request_id: str) -> Response:
    body = (
        '<?xml version="1.0" encoding="utf-8"?>'
        f"<Error><Code>{escape(refused.code)}</Code>"
        f"<Message>{escape(refused.message)}</Message></Error>"
    )
    return Response(
        body, refused.status, headers={"x-ms-request-id": request_id}, media_type="application/xml"
    )
