"""Admin tables of google.bigtable.admin.v2.

Written from the published .proto files at the commit named in SOURCE_COMMIT, by a short
script, never typed by hand. Numbers, names and enum values are the published ones. Nested
types are named Outer_Inner. Copies of other Google files carry a prefix (Iam_, Rpc_,
Longrunning_, Gtype_). messages.build reads these tables; app/cloud/grpc/bigtable.py uses them.
"""

SOURCE_COMMIT = "376e6be375320fe2b5c3539e2de10752406fff4b"

MESSAGES: dict[str, list[tuple[str, int, str]]] = {
    "AppProfile": [
        ("name", 1, "string"),
        ("etag", 2, "string"),
        ("description", 3, "string"),
        ("multi_cluster_routing_use_any", 5, "message AppProfile_MultiClusterRoutingUseAny"),
        ("single_cluster_routing", 6, "message AppProfile_SingleClusterRouting"),
        ("priority", 7, "enum AppProfile_Priority"),
        ("standard_isolation", 11, "message AppProfile_StandardIsolation"),
        ("data_boost_isolation_read_only", 10, "message AppProfile_DataBoostIsolationReadOnly"),
    ],
    "AppProfile_DataBoostIsolationReadOnly": [
        (
            "compute_billing_owner",
            1,
            "enum AppProfile_DataBoostIsolationReadOnly_ComputeBillingOwner",
        ),
    ],
    "AppProfile_MultiClusterRoutingUseAny": [
        ("cluster_ids", 1, "repeated string"),
        ("row_affinity", 3, "message AppProfile_MultiClusterRoutingUseAny_RowAffinity"),
    ],
    "AppProfile_MultiClusterRoutingUseAny_RowAffinity": [],
    "AppProfile_SingleClusterRouting": [
        ("cluster_id", 1, "string"),
        ("allow_transactional_writes", 2, "bool"),
    ],
    "AppProfile_StandardIsolation": [
        ("priority", 1, "enum AppProfile_Priority"),
        ("memory_config", 2, "message AppProfile_StandardIsolation_MemoryConfig"),
    ],
    "AppProfile_StandardIsolation_MemoryConfig": [],
    "AuthorizedView": [
        ("name", 1, "string"),
        ("subset_view", 2, "message AuthorizedView_SubsetView"),
        ("etag", 3, "string"),
        ("deletion_protection", 4, "bool"),
    ],
    "AuthorizedView_FamilySubsets": [
        ("qualifiers", 1, "repeated bytes"),
        ("qualifier_prefixes", 2, "repeated bytes"),
    ],
    "AuthorizedView_SubsetView": [
        ("row_prefixes", 1, "repeated bytes"),
        ("family_subsets", 2, "map string message AuthorizedView_FamilySubsets"),
    ],
    "AutoscalingLimits": [
        ("min_serve_nodes", 1, "int32"),
        ("max_serve_nodes", 2, "int32"),
    ],
    "AutoscalingTargets": [
        ("cpu_utilization_percent", 2, "int32"),
        ("storage_utilization_gib_per_node", 3, "int32"),
    ],
    "AvroSchema": [
        ("json_schemas", 1, "repeated string"),
    ],
    "Backup": [
        ("name", 1, "string"),
        ("source_table", 2, "string"),
        ("source_backup", 10, "string"),
        ("expire_time", 3, "message google.protobuf.Timestamp"),
        ("start_time", 4, "message google.protobuf.Timestamp"),
        ("end_time", 5, "message google.protobuf.Timestamp"),
        ("size_bytes", 6, "int64"),
        ("state", 7, "enum Backup_State"),
        ("encryption_info", 9, "message EncryptionInfo"),
        ("backup_type", 11, "enum Backup_BackupType"),
        ("hot_to_standard_time", 12, "message google.protobuf.Timestamp"),
    ],
    "BackupInfo": [
        ("backup", 1, "string"),
        ("start_time", 2, "message google.protobuf.Timestamp"),
        ("end_time", 3, "message google.protobuf.Timestamp"),
        ("source_table", 4, "string"),
        ("source_backup", 10, "string"),
    ],
    "ChangeStreamConfig": [
        ("retention_period", 1, "message google.protobuf.Duration"),
    ],
    "Cluster": [
        ("name", 1, "string"),
        ("location", 2, "string"),
        ("state", 3, "enum Cluster_State"),
        ("serve_nodes", 4, "int32"),
        ("node_scaling_factor", 9, "enum Cluster_NodeScalingFactor"),
        ("cluster_config", 7, "message Cluster_ClusterConfig"),
        ("default_storage_type", 5, "enum StorageType"),
        ("encryption_config", 6, "message Cluster_EncryptionConfig"),
    ],
    "Cluster_ClusterAutoscalingConfig": [
        ("autoscaling_limits", 1, "message AutoscalingLimits"),
        ("autoscaling_targets", 2, "message AutoscalingTargets"),
    ],
    "Cluster_ClusterConfig": [
        ("cluster_autoscaling_config", 1, "message Cluster_ClusterAutoscalingConfig"),
    ],
    "Cluster_EncryptionConfig": [
        ("kms_key_name", 1, "string"),
    ],
    "ColumnFamily": [
        ("gc_rule", 1, "message GcRule"),
        ("value_type", 3, "message Type"),
    ],
    "EncryptionInfo": [
        ("encryption_type", 3, "enum EncryptionInfo_EncryptionType"),
        ("encryption_status", 4, "message Rpc_Status"),
        ("kms_key_version", 2, "string"),
    ],
    "GcRule": [
        ("max_num_versions", 1, "int32"),
        ("max_age", 2, "message google.protobuf.Duration"),
        ("intersection", 3, "message GcRule_Intersection"),
        ("union", 4, "message GcRule_Union"),
    ],
    "GcRule_Intersection": [
        ("rules", 1, "repeated message GcRule"),
    ],
    "GcRule_Union": [
        ("rules", 1, "repeated message GcRule"),
    ],
    "HotTablet": [
        ("name", 1, "string"),
        ("table_name", 2, "string"),
        ("start_time", 3, "message google.protobuf.Timestamp"),
        ("end_time", 4, "message google.protobuf.Timestamp"),
        ("start_key", 5, "string"),
        ("end_key", 6, "string"),
        ("node_cpu_usage_percent", 7, "float"),
    ],
    "Instance": [
        ("name", 1, "string"),
        ("display_name", 2, "string"),
        ("state", 3, "enum Instance_State"),
        ("type", 4, "enum Instance_Type"),
        ("edition", 14, "enum Instance_Edition"),
        ("labels", 5, "map string string"),
        ("create_time", 7, "message google.protobuf.Timestamp"),
        ("satisfies_pzs", 8, "bool"),
        ("satisfies_pzi", 11, "bool"),
        ("tags", 12, "map string string"),
    ],
    "LogicalView": [
        ("name", 1, "string"),
        ("query", 2, "string"),
        ("etag", 3, "string"),
        ("deletion_protection", 6, "bool"),
    ],
    "MaterializedView": [
        ("name", 1, "string"),
        ("query", 2, "string"),
        ("etag", 3, "string"),
        ("deletion_protection", 6, "bool"),
    ],
    "MemoryLayer": [
        ("name", 1, "string"),
        ("memory_config", 2, "message MemoryLayer_MemoryConfig"),
        ("etag", 3, "string"),
        ("state", 4, "enum MemoryLayer_State"),
    ],
    "MemoryLayer_MemoryConfig": [],
    "OperationProgress": [
        ("progress_percent", 1, "int32"),
        ("start_time", 2, "message google.protobuf.Timestamp"),
        ("end_time", 3, "message google.protobuf.Timestamp"),
    ],
    "ProtoSchema": [
        ("proto_descriptors", 2, "bytes"),
    ],
    "RestoreInfo": [
        ("source_type", 1, "enum RestoreSourceType"),
        ("backup_info", 2, "message BackupInfo"),
    ],
    "Rpc_Status": [
        ("code", 1, "int32"),
        ("message", 2, "string"),
        ("details", 3, "repeated message google.protobuf.Any"),
    ],
    "SchemaBundle": [
        ("name", 1, "string"),
        ("proto_schema", 2, "message ProtoSchema"),
        ("avro_schema", 6, "message AvroSchema"),
        ("etag", 3, "string"),
    ],
    "Snapshot": [
        ("name", 1, "string"),
        ("source_table", 2, "message Table"),
        ("data_size_bytes", 3, "int64"),
        ("create_time", 4, "message google.protobuf.Timestamp"),
        ("delete_time", 5, "message google.protobuf.Timestamp"),
        ("state", 6, "enum Snapshot_State"),
        ("description", 7, "string"),
    ],
    "Table": [
        ("name", 1, "string"),
        ("cluster_states", 2, "map string message Table_ClusterState"),
        ("column_families", 3, "map string message ColumnFamily"),
        ("granularity", 4, "enum Table_TimestampGranularity"),
        ("restore_info", 6, "message RestoreInfo"),
        ("change_stream_config", 8, "message ChangeStreamConfig"),
        ("deletion_protection", 9, "bool"),
        ("automated_backup_policy", 13, "message Table_AutomatedBackupPolicy"),
        ("effective_automated_backup_policy", 19, "message Table_AutomatedBackupPolicy"),
        ("tiered_storage_config", 14, "message TieredStorageConfig"),
        ("row_key_schema", 15, "message Type_Struct"),
    ],
    "Table_AutomatedBackupPolicy": [
        ("retention_period", 1, "message google.protobuf.Duration"),
        ("frequency", 2, "message google.protobuf.Duration"),
        ("locations", 3, "repeated string"),
        ("keep_hot_duration", 4, "message google.protobuf.Duration"),
        ("disabled", 5, "bool"),
    ],
    "Table_ClusterState": [
        ("replication_state", 1, "enum Table_ClusterState_ReplicationState"),
        ("encryption_info", 2, "repeated message EncryptionInfo"),
    ],
    "TieredStorageConfig": [
        ("infrequent_access", 1, "message TieredStorageRule"),
    ],
    "TieredStorageRule": [
        ("include_if_older_than", 1, "message google.protobuf.Duration"),
    ],
    "Type": [
        ("bytes_type", 1, "message Type_Bytes"),
        ("string_type", 2, "message Type_String"),
        ("int64_type", 5, "message Type_Int64"),
        ("float32_type", 12, "message Type_Float32"),
        ("float64_type", 9, "message Type_Float64"),
        ("bool_type", 8, "message Type_Bool"),
        ("timestamp_type", 10, "message Type_Timestamp"),
        ("date_type", 11, "message Type_Date"),
        ("aggregate_type", 6, "message Type_Aggregate"),
        ("struct_type", 7, "message Type_Struct"),
        ("array_type", 3, "message Type_Array"),
        ("map_type", 4, "message Type_Map"),
        ("proto_type", 13, "message Type_Proto"),
        ("enum_type", 14, "message Type_Enum"),
    ],
    "Type_Aggregate": [
        ("input_type", 1, "message Type"),
        ("state_type", 2, "message Type"),
        ("sum", 4, "message Type_Aggregate_Sum"),
        ("hllpp_unique_count", 5, "message Type_Aggregate_HyperLogLogPlusPlusUniqueCount"),
        ("max", 6, "message Type_Aggregate_Max"),
        ("min", 7, "message Type_Aggregate_Min"),
    ],
    "Type_Aggregate_HyperLogLogPlusPlusUniqueCount": [],
    "Type_Aggregate_Max": [],
    "Type_Aggregate_Min": [],
    "Type_Aggregate_Sum": [],
    "Type_Array": [
        ("element_type", 1, "message Type"),
    ],
    "Type_Bool": [],
    "Type_Bytes": [
        ("encoding", 1, "message Type_Bytes_Encoding"),
    ],
    "Type_Bytes_Encoding": [
        ("raw", 1, "message Type_Bytes_Encoding_Raw"),
    ],
    "Type_Bytes_Encoding_Raw": [],
    "Type_Date": [],
    "Type_Enum": [
        ("schema_bundle_id", 1, "string"),
        ("enum_name", 2, "string"),
    ],
    "Type_Float32": [],
    "Type_Float64": [],
    "Type_Int64": [
        ("encoding", 1, "message Type_Int64_Encoding"),
    ],
    "Type_Int64_Encoding": [
        ("big_endian_bytes", 1, "message Type_Int64_Encoding_BigEndianBytes"),
        ("ordered_code_bytes", 2, "message Type_Int64_Encoding_OrderedCodeBytes"),
    ],
    "Type_Int64_Encoding_BigEndianBytes": [
        ("bytes_type", 1, "message Type_Bytes"),
    ],
    "Type_Int64_Encoding_OrderedCodeBytes": [],
    "Type_Map": [
        ("key_type", 1, "message Type"),
        ("value_type", 2, "message Type"),
    ],
    "Type_Proto": [
        ("schema_bundle_id", 1, "string"),
        ("message_name", 2, "string"),
    ],
    "Type_String": [
        ("encoding", 1, "message Type_String_Encoding"),
    ],
    "Type_String_Encoding": [
        ("utf8_raw", 1, "message Type_String_Encoding_Utf8Raw"),
        ("utf8_bytes", 2, "message Type_String_Encoding_Utf8Bytes"),
    ],
    "Type_String_Encoding_Utf8Bytes": [],
    "Type_String_Encoding_Utf8Raw": [],
    "Type_Struct": [
        ("fields", 1, "repeated message Type_Struct_Field"),
        ("encoding", 2, "message Type_Struct_Encoding"),
    ],
    "Type_Struct_Encoding": [
        ("singleton", 1, "message Type_Struct_Encoding_Singleton"),
        ("delimited_bytes", 2, "message Type_Struct_Encoding_DelimitedBytes"),
        ("ordered_code_bytes", 3, "message Type_Struct_Encoding_OrderedCodeBytes"),
    ],
    "Type_Struct_Encoding_DelimitedBytes": [
        ("delimiter", 1, "bytes"),
    ],
    "Type_Struct_Encoding_OrderedCodeBytes": [],
    "Type_Struct_Encoding_Singleton": [],
    "Type_Struct_Field": [
        ("field_name", 1, "string"),
        ("type", 2, "message Type"),
    ],
    "Type_Timestamp": [
        ("encoding", 1, "message Type_Timestamp_Encoding"),
    ],
    "Type_Timestamp_Encoding": [
        ("unix_micros_int64", 1, "message Type_Int64_Encoding"),
    ],
}

ENUMS: dict[str, list[tuple[str, int]]] = {
    "AppProfile_DataBoostIsolationReadOnly_ComputeBillingOwner": [
        ("COMPUTE_BILLING_OWNER_UNSPECIFIED", 0),
        ("HOST_PAYS", 1),
    ],
    "AppProfile_Priority": [
        ("PRIORITY_UNSPECIFIED", 0),
        ("PRIORITY_LOW", 1),
        ("PRIORITY_MEDIUM", 2),
        ("PRIORITY_HIGH", 3),
    ],
    "AuthorizedView_ResponseView": [
        ("RESPONSE_VIEW_UNSPECIFIED", 0),
        ("NAME_ONLY", 1),
        ("BASIC", 2),
        ("FULL", 3),
    ],
    "Backup_BackupType": [
        ("BACKUP_TYPE_UNSPECIFIED", 0),
        ("STANDARD", 1),
        ("HOT", 2),
    ],
    "Backup_State": [
        ("STATE_UNSPECIFIED", 0),
        ("CREATING", 1),
        ("READY", 2),
    ],
    "Cluster_NodeScalingFactor": [
        ("NODE_SCALING_FACTOR_UNSPECIFIED", 0),
        ("NODE_SCALING_FACTOR_1X", 1),
        ("NODE_SCALING_FACTOR_2X", 2),
    ],
    "Cluster_State": [
        ("STATE_NOT_KNOWN", 0),
        ("READY", 1),
        ("CREATING", 2),
        ("RESIZING", 3),
        ("DISABLED", 4),
    ],
    "EncryptionInfo_EncryptionType": [
        ("ENCRYPTION_TYPE_UNSPECIFIED", 0),
        ("GOOGLE_DEFAULT_ENCRYPTION", 1),
        ("CUSTOMER_MANAGED_ENCRYPTION", 2),
    ],
    "Instance_Edition": [
        ("EDITION_UNSPECIFIED", 0),
        ("ENTERPRISE", 1),
        ("ENTERPRISE_PLUS", 2),
    ],
    "Instance_State": [
        ("STATE_NOT_KNOWN", 0),
        ("READY", 1),
        ("CREATING", 2),
    ],
    "Instance_Type": [
        ("TYPE_UNSPECIFIED", 0),
        ("PRODUCTION", 1),
        ("DEVELOPMENT", 2),
    ],
    "MemoryLayer_State": [
        ("STATE_NOT_KNOWN", 0),
        ("READY", 1),
        ("ENABLING", 2),
        ("RESIZING", 3),
        ("DISABLED", 4),
    ],
    "RestoreSourceType": [
        ("RESTORE_SOURCE_TYPE_UNSPECIFIED", 0),
        ("BACKUP", 1),
    ],
    "Snapshot_State": [
        ("STATE_NOT_KNOWN", 0),
        ("READY", 1),
        ("CREATING", 2),
    ],
    "StorageType": [
        ("STORAGE_TYPE_UNSPECIFIED", 0),
        ("SSD", 1),
        ("HDD", 2),
    ],
    "Table_ClusterState_ReplicationState": [
        ("STATE_NOT_KNOWN", 0),
        ("INITIALIZING", 1),
        ("PLANNED_MAINTENANCE", 2),
        ("UNPLANNED_MAINTENANCE", 3),
        ("READY", 4),
        ("READY_OPTIMIZING", 5),
    ],
    "Table_TimestampGranularity": [
        ("TIMESTAMP_GRANULARITY_UNSPECIFIED", 0),
        ("MILLIS", 1),
        ("MICROS", 2),
    ],
    "Table_View": [
        ("VIEW_UNSPECIFIED", 0),
        ("NAME_ONLY", 1),
        ("SCHEMA_VIEW", 2),
        ("REPLICATION_VIEW", 3),
        ("ENCRYPTION_VIEW", 5),
        ("FULL", 4),
    ],
}
