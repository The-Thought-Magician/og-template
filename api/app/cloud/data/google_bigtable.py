"""Bigtable's gRPC methods, data and admin, as handlers on the JSON form of the requests.

Change streams are served from the change log (`google_bt_streams.py`). SQL queries (PrepareQuery,
ExecuteQuery) and logical views run in `google_bt_sql.py` and `google_bt_logical.py`. The calls that
need memory layers, or materialized views (a SQL query kept up to date in the background), are
refused with the cloud's error and a plain sentence.
"""

from collections.abc import Awaitable, Callable
from typing import Any

from app.cloud.call import Call, Refused
from app.cloud.data import google_bt_admin as admin
from app.cloud.data import google_bt_clusters as clusters
from app.cloud.data import google_bt_copies as copies
from app.cloud.data import google_bt_data as data
from app.cloud.data import google_bt_iam as iam
from app.cloud.data import google_bt_logical as logical
from app.cloud.data import google_bt_sql as sql
from app.cloud.data import google_bt_streams as streams
from app.cloud.data import google_bt_views as views
from app.cloud.data.google_names import Scope

Handler = Callable[[Call, Scope, dict[str, Any]], Awaitable[Any]]


def _refused(what: str) -> Refused:
    return Refused("UNIMPLEMENTED", f"{what} is not built on this server.", 501)


DATA: dict[str, Handler] = {
    "ReadRows": data.read_rows,
    "SampleRowKeys": data.sample_row_keys,
    "MutateRow": data.mutate_row,
    "MutateRows": data.mutate_rows,
    "CheckAndMutateRow": data.check_and_mutate,
    "ReadModifyWriteRow": data.read_modify_write,
    "PingAndWarm": data.ping_and_warm,
    "ReadChangeStream": streams.read_change_stream,
    "GenerateInitialChangeStreamPartitions": streams.generate_initial_partitions,
    "PrepareQuery": sql.prepare_query,
    "ExecuteQuery": sql.execute_query,
}
ADMIN_EXTRA: dict[str, Handler] = {
    "GetIamPolicy": iam.get_iam_policy,
    "SetIamPolicy": iam.set_iam_policy,
    "TestIamPermissions": iam.test_iam_permissions,
    "ListHotTablets": iam.list_hot_tablets,
    "SnapshotTable": copies.snapshot_table,
    "GetSnapshot": copies.get_snapshot,
    "ListSnapshots": copies.list_snapshots,
    "DeleteSnapshot": copies.delete_snapshot,
    "CreateTableFromSnapshot": copies.create_table_from_snapshot,
    "CreateBackup": copies.create_backup,
    "GetBackup": copies.get_backup,
    "ListBackups": copies.list_backups,
    "UpdateBackup": copies.update_backup,
    "DeleteBackup": copies.delete_backup,
    "CopyBackup": copies.copy_backup,
    "RestoreTable": copies.restore_table,
    "CreateAuthorizedView": views.create_authorized_view,
    "GetAuthorizedView": views.get_authorized_view,
    "ListAuthorizedViews": views.list_authorized_views,
    "UpdateAuthorizedView": views.update_authorized_view,
    "DeleteAuthorizedView": views.delete_authorized_view,
    "CreateSchemaBundle": views.create_schema_bundle,
    "GetSchemaBundle": views.get_schema_bundle,
    "ListSchemaBundles": views.list_schema_bundles,
    "UpdateSchemaBundle": views.update_schema_bundle,
    "DeleteSchemaBundle": views.delete_schema_bundle,
    "CreateLogicalView": logical.create_logical_view,
    "GetLogicalView": logical.get_logical_view,
    "ListLogicalViews": logical.list_logical_views,
    "UpdateLogicalView": logical.update_logical_view,
    "DeleteLogicalView": logical.delete_logical_view,
}
ADMIN: dict[str, Handler] = {
    "CreateInstance": admin.create_instance,
    "GetInstance": admin.get_instance,
    "ListInstances": admin.list_instances,
    "UpdateInstance": admin.update_instance,
    "PartialUpdateInstance": admin.partial_update_instance,
    "DeleteInstance": admin.delete_instance,
    "CreateCluster": clusters.create_cluster,
    "GetCluster": clusters.get_cluster,
    "ListClusters": clusters.list_clusters,
    "UpdateCluster": clusters.update_cluster,
    "PartialUpdateCluster": clusters.partial_update_cluster,
    "DeleteCluster": clusters.delete_cluster,
    "CreateAppProfile": clusters.create_app_profile,
    "GetAppProfile": clusters.get_app_profile,
    "ListAppProfiles": clusters.list_app_profiles,
    "UpdateAppProfile": clusters.update_app_profile,
    "DeleteAppProfile": clusters.delete_app_profile,
    "CreateTable": admin.create_table,
    "GetTable": admin.get_table,
    "ListTables": admin.list_tables,
    "UpdateTable": admin.update_table,
    "DeleteTable": admin.delete_table,
    "UndeleteTable": admin.undelete_table,
    "ModifyColumnFamilies": admin.modify_column_families,
    "DropRowRange": admin.drop_row_range,
    "CheckConsistency": admin.check_consistency,
    "GenerateConsistencyToken": admin.generate_consistency_token,
}
REFUSED: dict[str, str] = {
    "GetMemoryLayer": "Memory layers",
    "UpdateMemoryLayer": "Memory layers",
    "ListMemoryLayers": "Memory layers",
    "CreateMaterializedView": "Materialized views",
    "GetMaterializedView": "Materialized views",
    "ListMaterializedViews": "Materialized views",
    "UpdateMaterializedView": "Materialized views",
    "DeleteMaterializedView": "Materialized views",
}


async def unary(call: Call, caller: Scope, method: str, request: dict[str, Any]) -> Any:
    """Answers one Bigtable call. A stream answer is a list, one item per message."""
    if method in REFUSED:
        raise _refused(REFUSED[method])
    handler = DATA.get(method) or ADMIN.get(method) or ADMIN_EXTRA.get(method)
    if handler is None:
        raise Refused("UNIMPLEMENTED", "This Bigtable call is not known on this server.", 501)
    return await handler(call, caller, request)
