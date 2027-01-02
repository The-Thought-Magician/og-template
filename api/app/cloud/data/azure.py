"""Azure's data services on our cloud server: Table Storage and Cosmos DB for NoSQL.

The server asks `matches` before it runs the other clouds' data handlers, and calls `answer` with
the call's transaction. Cosmos is asked first, because its authorization header is the only
form its SDK sends. A service that is switched off is refused with the cloud's own error shape
and a plain sentence that says what to set.

Handler interface, as the other parts of this package have it:

- `matches(raw_path, query, headers) -> bool`
- `async answer(call: Call) -> Response`; a refusal is raised as a `Failure`, and `render` shapes
  it.
- `render(refused, request_id) -> Response`, `INTERNAL` and `STORE`.
"""

from collections.abc import Mapping

from starlette.responses import Response

from app.cloud.call import Call
from app.cloud.data import azure_auth, azure_cosmos, azure_cosmos_auth, azure_tables
from app.cloud.data.azure_errors import INTERNAL, STORE, cosmos, render, table
from app.cloud.data.settings_azure import load

__all__ = ["INTERNAL", "STORE", "answer", "matches", "render"]


def matches(raw_path: str, query: str, headers: Mapping[str, str]) -> bool:
    """Whether a call belongs to Table Storage or Cosmos DB for NoSQL."""
    return azure_cosmos.matches(raw_path, headers) or azure_tables.matches(raw_path, query, headers)


async def answer(call: Call) -> Response:
    settings = load()
    if azure_cosmos.matches(call.request.raw_path, call.request.headers):
        if not settings.azure_cosmos_enabled:
            raise cosmos(
                "ServiceUnavailable",
                "Cosmos DB is switched off on this server. Set AZURE_COSMOS_ENABLED to true.",
                503,
            )
        caller = await azure_cosmos_auth.caller(call)
        return await azure_cosmos.answer(call, caller)
    if not settings.azure_tables_enabled:
        raise table(
            "ServiceUnavailable",
            "Table Storage is switched off on this server. Set AZURE_TABLES_ENABLED to true.",
            503,
        )
    caller = await azure_auth.caller(call)
    return await azure_tables.answer(call, caller)
