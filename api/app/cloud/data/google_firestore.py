"""Firestore's methods, by their gRPC name, as handlers on the JSON form of the requests.

The REST router calls `unary`. The gRPC server calls `unary` for the one-answer calls, and the two
stream calls directly: `google_listen.listen` for Listen and `google_write.write` for Write. Those
two streams are gRPC only, as Google's own are, so a REST call to them is refused with a sentence.
"""

from collections.abc import Awaitable, Callable
from typing import Any

from app.cloud.call import Call, Refused
from app.cloud.data import google_documents as docs
from app.cloud.data import google_fs_admin as admin
from app.cloud.data import google_fs_backup as backup
from app.cloud.data import google_fs_clone as clone
from app.cloud.data import google_fs_indexes as indexes
from app.cloud.data import google_pipeline as pipeline
from app.cloud.data import google_query as query
from app.cloud.data.google_names import Scope

Handler = Callable[[Call, Scope, dict[str, Any]], Awaitable[Any]]

UNARY: dict[str, Handler] = {
    "GetDocument": docs.get_document,
    "ListDocuments": docs.list_documents,
    "CreateDocument": docs.create_document,
    "UpdateDocument": docs.update_document,
    "DeleteDocument": docs.delete_document,
    "BatchGetDocuments": docs.batch_get,
    "BatchWrite": docs.batch_write,
    "BeginTransaction": docs.begin_transaction,
    "Commit": docs.commit,
    "Rollback": docs.rollback,
    "RunQuery": query.run_query,
    "RunAggregationQuery": query.run_aggregation,
    "PartitionQuery": query.partition_query,
    "ListCollectionIds": query.list_collection_ids,
    "ExecutePipeline": pipeline.execute,
    **admin.ADMIN,
    **indexes.ADMIN_INDEXES,
    **backup.ADMIN_BACKUPS,
    **clone.ADMIN_CLONE,
}
STREAMS = {
    "Listen": "Listen is a gRPC stream, so a REST call cannot watch. Use the gRPC address.",
    "Write": "Write is a gRPC stream, so a REST call cannot write this way. Use Commit or "
    "BatchWrite, or the gRPC address.",
}


async def unary(call: Call, caller: Scope, method: str, request: dict[str, Any]) -> Any:
    """Answers one call. The gRPC streams are not answered here."""
    if method in STREAMS:
        raise Refused("UNIMPLEMENTED", STREAMS[method], 501)
    handler = UNARY.get(method)
    if handler is None:
        raise Refused("UNIMPLEMENTED", "This Firestore call is not known on this server.", 501)
    return await handler(call, caller, request)
