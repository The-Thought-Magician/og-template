"""Admin call tables of google.bigtable.admin.v2 and the IAM calls.

Written from the published .proto files at the commit named in SOURCE_COMMIT, by a short
script, never typed by hand. Numbers, names and enum values are the published ones. Nested
types are named Outer_Inner. Copies of other Google files carry a prefix (Iam_, Rpc_,
Longrunning_, Gtype_). messages.build reads these tables; app/cloud/grpc/bigtable.py uses them.
"""

SOURCE_COMMIT = "376e6be375320fe2b5c3539e2de10752406fff4b"

MESSAGES: dict[str, list[tuple[str, int, str]]] = {
    "CheckConsistencyRequest": [
        ("name", 1, "string"),
        ("consistency_token", 2, "string"),
        ("standard_read_remote_writes", 3, "message StandardReadRemoteWrites"),
        ("data_boost_read_local_writes", 4, "message DataBoostReadLocalWrites"),
    ],
    "CheckConsistencyResponse": [
        ("consistent", 1, "bool"),
    ],
    "CopyBackupMetadata": [
        ("name", 1, "string"),
        ("source_backup_info", 2, "message BackupInfo"),
        ("progress", 3, "message OperationProgress"),
    ],
    "CopyBackupRequest": [
        ("parent", 1, "string"),
        ("backup_id", 2, "string"),
        ("source_backup", 3, "string"),
        ("expire_time", 4, "message google.protobuf.Timestamp"),
    ],
    "CreateAppProfileRequest": [
        ("parent", 1, "string"),
        ("app_profile_id", 2, "string"),
        ("app_profile", 3, "message AppProfile"),
        ("ignore_warnings", 4, "bool"),
    ],
    "CreateAuthorizedViewMetadata": [
        ("original_request", 1, "message CreateAuthorizedViewRequest"),
        ("request_time", 2, "message google.protobuf.Timestamp"),
        ("finish_time", 3, "message google.protobuf.Timestamp"),
    ],
    "CreateAuthorizedViewRequest": [
        ("parent", 1, "string"),
        ("authorized_view_id", 2, "string"),
        ("authorized_view", 3, "message AuthorizedView"),
    ],
    "CreateBackupMetadata": [
        ("name", 1, "string"),
        ("source_table", 2, "string"),
        ("start_time", 3, "message google.protobuf.Timestamp"),
        ("end_time", 4, "message google.protobuf.Timestamp"),
    ],
    "CreateBackupRequest": [
        ("parent", 1, "string"),
        ("backup_id", 2, "string"),
        ("backup", 3, "message Backup"),
    ],
    "CreateClusterMetadata": [
        ("original_request", 1, "message CreateClusterRequest"),
        ("request_time", 2, "message google.protobuf.Timestamp"),
        ("finish_time", 3, "message google.protobuf.Timestamp"),
        ("tables", 4, "map string message CreateClusterMetadata_TableProgress"),
    ],
    "CreateClusterMetadata_TableProgress": [
        ("estimated_size_bytes", 2, "int64"),
        ("estimated_copied_bytes", 3, "int64"),
        ("state", 4, "enum CreateClusterMetadata_TableProgress_State"),
    ],
    "CreateClusterRequest": [
        ("parent", 1, "string"),
        ("cluster_id", 2, "string"),
        ("cluster", 3, "message Cluster"),
    ],
    "CreateInstanceMetadata": [
        ("original_request", 1, "message CreateInstanceRequest"),
        ("request_time", 2, "message google.protobuf.Timestamp"),
        ("finish_time", 3, "message google.protobuf.Timestamp"),
    ],
    "CreateInstanceRequest": [
        ("parent", 1, "string"),
        ("instance_id", 2, "string"),
        ("instance", 3, "message Instance"),
        ("clusters", 4, "map string message Cluster"),
    ],
    "CreateLogicalViewMetadata": [
        ("original_request", 1, "message CreateLogicalViewRequest"),
        ("start_time", 2, "message google.protobuf.Timestamp"),
        ("end_time", 3, "message google.protobuf.Timestamp"),
    ],
    "CreateLogicalViewRequest": [
        ("parent", 1, "string"),
        ("logical_view_id", 2, "string"),
        ("logical_view", 3, "message LogicalView"),
    ],
    "CreateMaterializedViewMetadata": [
        ("original_request", 1, "message CreateMaterializedViewRequest"),
        ("start_time", 2, "message google.protobuf.Timestamp"),
        ("end_time", 3, "message google.protobuf.Timestamp"),
    ],
    "CreateMaterializedViewRequest": [
        ("parent", 1, "string"),
        ("materialized_view_id", 2, "string"),
        ("materialized_view", 3, "message MaterializedView"),
    ],
    "CreateSchemaBundleMetadata": [
        ("name", 1, "string"),
        ("start_time", 2, "message google.protobuf.Timestamp"),
        ("end_time", 3, "message google.protobuf.Timestamp"),
    ],
    "CreateSchemaBundleRequest": [
        ("parent", 1, "string"),
        ("schema_bundle_id", 2, "string"),
        ("schema_bundle", 3, "message SchemaBundle"),
    ],
    "CreateTableFromSnapshotMetadata": [
        ("original_request", 1, "message CreateTableFromSnapshotRequest"),
        ("request_time", 2, "message google.protobuf.Timestamp"),
        ("finish_time", 3, "message google.protobuf.Timestamp"),
    ],
    "CreateTableFromSnapshotRequest": [
        ("parent", 1, "string"),
        ("table_id", 2, "string"),
        ("source_snapshot", 3, "string"),
    ],
    "CreateTableRequest": [
        ("parent", 1, "string"),
        ("table_id", 2, "string"),
        ("table", 3, "message Table"),
        ("initial_splits", 4, "repeated message CreateTableRequest_Split"),
    ],
    "CreateTableRequest_Split": [
        ("key", 1, "bytes"),
    ],
    "DataBoostReadLocalWrites": [],
    "DeleteAppProfileRequest": [
        ("name", 1, "string"),
        ("ignore_warnings", 2, "bool"),
    ],
    "DeleteAuthorizedViewRequest": [
        ("name", 1, "string"),
        ("etag", 2, "string"),
    ],
    "DeleteBackupRequest": [
        ("name", 1, "string"),
    ],
    "DeleteClusterRequest": [
        ("name", 1, "string"),
    ],
    "DeleteInstanceRequest": [
        ("name", 1, "string"),
    ],
    "DeleteLogicalViewRequest": [
        ("name", 1, "string"),
        ("etag", 2, "string"),
    ],
    "DeleteMaterializedViewRequest": [
        ("name", 1, "string"),
        ("etag", 2, "string"),
    ],
    "DeleteSchemaBundleRequest": [
        ("name", 1, "string"),
        ("etag", 2, "string"),
    ],
    "DeleteSnapshotRequest": [
        ("name", 1, "string"),
    ],
    "DeleteTableRequest": [
        ("name", 1, "string"),
    ],
    "DropRowRangeRequest": [
        ("name", 1, "string"),
        ("row_key_prefix", 2, "bytes"),
        ("delete_all_data_from_table", 3, "bool"),
    ],
    "GenerateConsistencyTokenRequest": [
        ("name", 1, "string"),
    ],
    "GenerateConsistencyTokenResponse": [
        ("consistency_token", 1, "string"),
    ],
    "GetAppProfileRequest": [
        ("name", 1, "string"),
    ],
    "GetAuthorizedViewRequest": [
        ("name", 1, "string"),
        ("view", 2, "enum AuthorizedView_ResponseView"),
    ],
    "GetBackupRequest": [
        ("name", 1, "string"),
    ],
    "GetClusterRequest": [
        ("name", 1, "string"),
    ],
    "GetInstanceRequest": [
        ("name", 1, "string"),
    ],
    "GetLogicalViewRequest": [
        ("name", 1, "string"),
    ],
    "GetMaterializedViewRequest": [
        ("name", 1, "string"),
    ],
    "GetMemoryLayerRequest": [
        ("name", 1, "string"),
    ],
    "GetSchemaBundleRequest": [
        ("name", 1, "string"),
    ],
    "GetSnapshotRequest": [
        ("name", 1, "string"),
    ],
    "GetTableRequest": [
        ("name", 1, "string"),
        ("view", 2, "enum Table_View"),
    ],
    "Gtype_Expr": [
        ("expression", 1, "string"),
        ("title", 2, "string"),
        ("description", 3, "string"),
        ("location", 4, "string"),
    ],
    "Iam_AuditConfig": [
        ("service", 1, "string"),
        ("audit_log_configs", 3, "repeated message Iam_AuditLogConfig"),
    ],
    "Iam_AuditConfigDelta": [
        ("action", 1, "enum Iam_AuditConfigDelta_Action"),
        ("service", 2, "string"),
        ("exempted_member", 3, "string"),
        ("log_type", 4, "string"),
    ],
    "Iam_AuditLogConfig": [
        ("log_type", 1, "enum Iam_AuditLogConfig_LogType"),
        ("exempted_members", 2, "repeated string"),
    ],
    "Iam_Binding": [
        ("role", 1, "string"),
        ("members", 2, "repeated string"),
        ("condition", 3, "message Gtype_Expr"),
    ],
    "Iam_BindingDelta": [
        ("action", 1, "enum Iam_BindingDelta_Action"),
        ("role", 2, "string"),
        ("member", 3, "string"),
        ("condition", 4, "message Gtype_Expr"),
    ],
    "Iam_GetIamPolicyRequest": [
        ("resource", 1, "string"),
        ("options", 2, "message Iam_GetPolicyOptions"),
    ],
    "Iam_GetPolicyOptions": [
        ("requested_policy_version", 1, "int32"),
    ],
    "Iam_Policy": [
        ("version", 1, "int32"),
        ("bindings", 4, "repeated message Iam_Binding"),
        ("audit_configs", 6, "repeated message Iam_AuditConfig"),
        ("etag", 3, "bytes"),
    ],
    "Iam_PolicyDelta": [
        ("binding_deltas", 1, "repeated message Iam_BindingDelta"),
        ("audit_config_deltas", 2, "repeated message Iam_AuditConfigDelta"),
    ],
    "Iam_SetIamPolicyRequest": [
        ("resource", 1, "string"),
        ("policy", 2, "message Iam_Policy"),
        ("update_mask", 3, "message google.protobuf.FieldMask"),
    ],
    "Iam_TestIamPermissionsRequest": [
        ("resource", 1, "string"),
        ("permissions", 2, "repeated string"),
    ],
    "Iam_TestIamPermissionsResponse": [
        ("permissions", 1, "repeated string"),
    ],
    "ListAppProfilesRequest": [
        ("parent", 1, "string"),
        ("page_size", 3, "int32"),
        ("page_token", 2, "string"),
    ],
    "ListAppProfilesResponse": [
        ("app_profiles", 1, "repeated message AppProfile"),
        ("next_page_token", 2, "string"),
        ("failed_locations", 3, "repeated string"),
    ],
    "ListAuthorizedViewsRequest": [
        ("parent", 1, "string"),
        ("page_size", 2, "int32"),
        ("page_token", 3, "string"),
        ("view", 4, "enum AuthorizedView_ResponseView"),
    ],
    "ListAuthorizedViewsResponse": [
        ("authorized_views", 1, "repeated message AuthorizedView"),
        ("next_page_token", 2, "string"),
    ],
    "ListBackupsRequest": [
        ("parent", 1, "string"),
        ("filter", 2, "string"),
        ("order_by", 3, "string"),
        ("page_size", 4, "int32"),
        ("page_token", 5, "string"),
    ],
    "ListBackupsResponse": [
        ("backups", 1, "repeated message Backup"),
        ("next_page_token", 2, "string"),
    ],
    "ListClustersRequest": [
        ("parent", 1, "string"),
        ("page_token", 2, "string"),
    ],
    "ListClustersResponse": [
        ("clusters", 1, "repeated message Cluster"),
        ("failed_locations", 2, "repeated string"),
        ("next_page_token", 3, "string"),
    ],
    "ListHotTabletsRequest": [
        ("parent", 1, "string"),
        ("start_time", 2, "message google.protobuf.Timestamp"),
        ("end_time", 3, "message google.protobuf.Timestamp"),
        ("page_size", 4, "int32"),
        ("page_token", 5, "string"),
    ],
    "ListHotTabletsResponse": [
        ("hot_tablets", 1, "repeated message HotTablet"),
        ("next_page_token", 2, "string"),
    ],
    "ListInstancesRequest": [
        ("parent", 1, "string"),
        ("page_token", 2, "string"),
    ],
    "ListInstancesResponse": [
        ("instances", 1, "repeated message Instance"),
        ("failed_locations", 2, "repeated string"),
        ("next_page_token", 3, "string"),
    ],
    "ListLogicalViewsRequest": [
        ("parent", 1, "string"),
        ("page_size", 2, "int32"),
        ("page_token", 3, "string"),
    ],
    "ListLogicalViewsResponse": [
        ("logical_views", 1, "repeated message LogicalView"),
        ("next_page_token", 2, "string"),
    ],
    "ListMaterializedViewsRequest": [
        ("parent", 1, "string"),
        ("page_size", 2, "int32"),
        ("page_token", 3, "string"),
    ],
    "ListMaterializedViewsResponse": [
        ("materialized_views", 1, "repeated message MaterializedView"),
        ("next_page_token", 2, "string"),
    ],
    "ListMemoryLayersRequest": [
        ("parent", 1, "string"),
        ("page_size", 2, "int32"),
        ("page_token", 3, "string"),
    ],
    "ListMemoryLayersResponse": [
        ("memory_layers", 1, "repeated message MemoryLayer"),
        ("failed_locations", 2, "repeated string"),
        ("next_page_token", 3, "string"),
    ],
    "ListSchemaBundlesRequest": [
        ("parent", 1, "string"),
        ("page_size", 2, "int32"),
        ("page_token", 3, "string"),
    ],
    "ListSchemaBundlesResponse": [
        ("schema_bundles", 1, "repeated message SchemaBundle"),
        ("next_page_token", 2, "string"),
    ],
    "ListSnapshotsRequest": [
        ("parent", 1, "string"),
        ("page_size", 2, "int32"),
        ("page_token", 3, "string"),
    ],
    "ListSnapshotsResponse": [
        ("snapshots", 1, "repeated message Snapshot"),
        ("next_page_token", 2, "string"),
    ],
    "ListTablesRequest": [
        ("parent", 1, "string"),
        ("view", 2, "enum Table_View"),
        ("page_size", 4, "int32"),
        ("page_token", 3, "string"),
    ],
    "ListTablesResponse": [
        ("tables", 1, "repeated message Table"),
        ("next_page_token", 2, "string"),
    ],
    "Longrunning_CancelOperationRequest": [
        ("name", 1, "string"),
    ],
    "Longrunning_DeleteOperationRequest": [
        ("name", 1, "string"),
    ],
    "Longrunning_GetOperationRequest": [
        ("name", 1, "string"),
    ],
    "Longrunning_ListOperationsRequest": [
        ("name", 4, "string"),
        ("filter", 1, "string"),
        ("page_size", 2, "int32"),
        ("page_token", 3, "string"),
        ("return_partial_success", 5, "bool"),
    ],
    "Longrunning_ListOperationsResponse": [
        ("operations", 1, "repeated message Longrunning_Operation"),
        ("next_page_token", 2, "string"),
        ("unreachable", 3, "repeated string"),
    ],
    "Longrunning_Operation": [
        ("name", 1, "string"),
        ("metadata", 2, "message google.protobuf.Any"),
        ("done", 3, "bool"),
        ("error", 4, "message Rpc_Status"),
        ("response", 5, "message google.protobuf.Any"),
    ],
    "Longrunning_OperationInfo": [
        ("response_type", 1, "string"),
        ("metadata_type", 2, "string"),
    ],
    "Longrunning_WaitOperationRequest": [
        ("name", 1, "string"),
        ("timeout", 2, "message google.protobuf.Duration"),
    ],
    "ModifyColumnFamiliesRequest": [
        ("name", 1, "string"),
        ("modifications", 2, "repeated message ModifyColumnFamiliesRequest_Modification"),
        ("ignore_warnings", 3, "bool"),
    ],
    "ModifyColumnFamiliesRequest_Modification": [
        ("id", 1, "string"),
        ("create", 2, "message ColumnFamily"),
        ("update", 3, "message ColumnFamily"),
        ("drop", 4, "bool"),
        ("update_mask", 6, "message google.protobuf.FieldMask"),
    ],
    "OptimizeRestoredTableMetadata": [
        ("name", 1, "string"),
        ("progress", 2, "message OperationProgress"),
    ],
    "PartialUpdateClusterMetadata": [
        ("request_time", 1, "message google.protobuf.Timestamp"),
        ("finish_time", 2, "message google.protobuf.Timestamp"),
        ("original_request", 3, "message PartialUpdateClusterRequest"),
    ],
    "PartialUpdateClusterRequest": [
        ("cluster", 1, "message Cluster"),
        ("update_mask", 2, "message google.protobuf.FieldMask"),
    ],
    "PartialUpdateInstanceRequest": [
        ("instance", 1, "message Instance"),
        ("update_mask", 2, "message google.protobuf.FieldMask"),
    ],
    "RestoreTableMetadata": [
        ("name", 1, "string"),
        ("source_type", 2, "enum RestoreSourceType"),
        ("backup_info", 3, "message BackupInfo"),
        ("optimize_table_operation_name", 4, "string"),
        ("progress", 5, "message OperationProgress"),
    ],
    "RestoreTableRequest": [
        ("parent", 1, "string"),
        ("table_id", 2, "string"),
        ("backup", 3, "string"),
        ("table", 5, "message Table"),
        ("update_mask", 6, "message google.protobuf.FieldMask"),
    ],
    "Rpc_Status": [
        ("code", 1, "int32"),
        ("message", 2, "string"),
        ("details", 3, "repeated message google.protobuf.Any"),
    ],
    "SnapshotTableMetadata": [
        ("original_request", 1, "message SnapshotTableRequest"),
        ("request_time", 2, "message google.protobuf.Timestamp"),
        ("finish_time", 3, "message google.protobuf.Timestamp"),
    ],
    "SnapshotTableRequest": [
        ("name", 1, "string"),
        ("cluster", 2, "string"),
        ("snapshot_id", 3, "string"),
        ("ttl", 4, "message google.protobuf.Duration"),
        ("description", 5, "string"),
    ],
    "StandardReadRemoteWrites": [],
    "UndeleteTableMetadata": [
        ("name", 1, "string"),
        ("start_time", 2, "message google.protobuf.Timestamp"),
        ("end_time", 3, "message google.protobuf.Timestamp"),
    ],
    "UndeleteTableRequest": [
        ("name", 1, "string"),
    ],
    "UpdateAppProfileMetadata": [],
    "UpdateAppProfileRequest": [
        ("app_profile", 1, "message AppProfile"),
        ("update_mask", 2, "message google.protobuf.FieldMask"),
        ("ignore_warnings", 3, "bool"),
    ],
    "UpdateAuthorizedViewMetadata": [
        ("original_request", 1, "message UpdateAuthorizedViewRequest"),
        ("request_time", 2, "message google.protobuf.Timestamp"),
        ("finish_time", 3, "message google.protobuf.Timestamp"),
    ],
    "UpdateAuthorizedViewRequest": [
        ("authorized_view", 1, "message AuthorizedView"),
        ("update_mask", 2, "message google.protobuf.FieldMask"),
        ("ignore_warnings", 3, "bool"),
    ],
    "UpdateBackupRequest": [
        ("backup", 1, "message Backup"),
        ("update_mask", 2, "message google.protobuf.FieldMask"),
    ],
    "UpdateClusterMetadata": [
        ("original_request", 1, "message Cluster"),
        ("request_time", 2, "message google.protobuf.Timestamp"),
        ("finish_time", 3, "message google.protobuf.Timestamp"),
    ],
    "UpdateInstanceMetadata": [
        ("original_request", 1, "message PartialUpdateInstanceRequest"),
        ("request_time", 2, "message google.protobuf.Timestamp"),
        ("finish_time", 3, "message google.protobuf.Timestamp"),
    ],
    "UpdateLogicalViewMetadata": [
        ("original_request", 1, "message UpdateLogicalViewRequest"),
        ("start_time", 2, "message google.protobuf.Timestamp"),
        ("end_time", 3, "message google.protobuf.Timestamp"),
    ],
    "UpdateLogicalViewRequest": [
        ("logical_view", 1, "message LogicalView"),
        ("update_mask", 2, "message google.protobuf.FieldMask"),
    ],
    "UpdateMaterializedViewMetadata": [
        ("original_request", 1, "message UpdateMaterializedViewRequest"),
        ("start_time", 2, "message google.protobuf.Timestamp"),
        ("end_time", 3, "message google.protobuf.Timestamp"),
    ],
    "UpdateMaterializedViewRequest": [
        ("materialized_view", 1, "message MaterializedView"),
        ("update_mask", 2, "message google.protobuf.FieldMask"),
    ],
    "UpdateMemoryLayerMetadata": [
        ("original_request", 1, "message UpdateMemoryLayerRequest"),
        ("request_time", 2, "message google.protobuf.Timestamp"),
        ("finish_time", 3, "message google.protobuf.Timestamp"),
    ],
    "UpdateMemoryLayerRequest": [
        ("memory_layer", 1, "message MemoryLayer"),
        ("update_mask", 2, "message google.protobuf.FieldMask"),
    ],
    "UpdateSchemaBundleMetadata": [
        ("name", 1, "string"),
        ("start_time", 2, "message google.protobuf.Timestamp"),
        ("end_time", 3, "message google.protobuf.Timestamp"),
    ],
    "UpdateSchemaBundleRequest": [
        ("schema_bundle", 1, "message SchemaBundle"),
        ("update_mask", 2, "message google.protobuf.FieldMask"),
        ("ignore_warnings", 3, "bool"),
    ],
    "UpdateTableMetadata": [
        ("name", 1, "string"),
        ("start_time", 2, "message google.protobuf.Timestamp"),
        ("end_time", 3, "message google.protobuf.Timestamp"),
    ],
    "UpdateTableRequest": [
        ("table", 1, "message Table"),
        ("update_mask", 2, "message google.protobuf.FieldMask"),
        ("ignore_warnings", 3, "bool"),
    ],
}

ENUMS: dict[str, list[tuple[str, int]]] = {
    "CreateClusterMetadata_TableProgress_State": [
        ("STATE_UNSPECIFIED", 0),
        ("PENDING", 1),
        ("COPYING", 2),
        ("COMPLETED", 3),
        ("CANCELLED", 4),
    ],
    "Iam_AuditConfigDelta_Action": [
        ("ACTION_UNSPECIFIED", 0),
        ("ADD", 1),
        ("REMOVE", 2),
    ],
    "Iam_AuditLogConfig_LogType": [
        ("LOG_TYPE_UNSPECIFIED", 0),
        ("ADMIN_READ", 1),
        ("DATA_WRITE", 2),
        ("DATA_READ", 3),
    ],
    "Iam_BindingDelta_Action": [
        ("ACTION_UNSPECIFIED", 0),
        ("ADD", 1),
        ("REMOVE", 2),
    ],
}
