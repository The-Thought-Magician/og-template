"""Session tables of google.bigtable.v2 (refused calls).

Written from the published .proto files at the commit named in SOURCE_COMMIT, by a short
script, never typed by hand. Numbers, names and enum values are the published ones. Nested
types are named Outer_Inner. Copies of other Google files carry a prefix (Iam_, Rpc_,
Longrunning_, Gtype_). messages.build reads these tables; app/cloud/grpc/bigtable.py uses them.
"""

SOURCE_COMMIT = "376e6be375320fe2b5c3539e2de10752406fff4b"

MESSAGES: dict[str, list[tuple[str, int, str]]] = {
    "AuthorizedViewRequest": [
        ("read_row", 1, "message SessionReadRowRequest"),
        ("mutate_row", 2, "message SessionMutateRowRequest"),
        ("read_rows", 3, "message SessionReadRowsRequest"),
        ("check_and_mutate_row", 4, "message SessionCheckAndMutateRowRequest"),
        ("read_modify_write_row", 5, "message SessionReadModifyWriteRowRequest"),
        ("mutate_rows", 6, "message SessionMutateRowsRequest"),
    ],
    "AuthorizedViewResponse": [
        ("read_row", 1, "message SessionReadRowResponse"),
        ("mutate_row", 2, "message SessionMutateRowResponse"),
        ("read_rows", 3, "message SessionReadRowsResponse"),
        ("check_and_mutate_row", 4, "message SessionCheckAndMutateRowResponse"),
        ("read_modify_write_row", 5, "message SessionReadModifyWriteRowResponse"),
        ("mutate_rows", 6, "message SessionMutateRowsResponse"),
    ],
    "BackendIdentifier": [
        ("google_frontend_id", 1, "int64"),
        ("application_frontend_id", 2, "int64"),
        ("application_frontend_zone", 3, "string"),
    ],
    "CancelVirtualRpcRequest": [
        ("rpc_id", 1, "int64"),
    ],
    "ClientConfiguration": [
        ("session_configuration", 2, "message SessionClientConfiguration"),
        ("stop_polling", 3, "bool"),
        ("polling_interval", 4, "message google.protobuf.Duration"),
        ("polling_configuration", 5, "message ClientConfiguration_PollingConfiguration"),
        ("telemetry_configuration", 6, "message TelemetryConfiguration"),
    ],
    "ClientConfiguration_PollingConfiguration": [
        ("polling_interval", 1, "message google.protobuf.Duration"),
        ("validity_duration", 2, "message google.protobuf.Duration"),
        ("max_rpc_retry_count", 6, "int32"),
    ],
    "CloseSessionRequest": [
        ("reason", 1, "enum CloseSessionRequest_CloseSessionReason"),
        ("description", 2, "string"),
    ],
    "ClusterInformation": [
        ("cluster_id", 1, "string"),
        ("zone_id", 2, "string"),
    ],
    "ContinueVirtualRpcRequest": [
        ("rpc_id", 1, "int64"),
    ],
    "ErrorResponse": [
        ("rpc_id", 1, "int64"),
        ("cluster_info", 2, "message ClusterInformation"),
        ("status", 3, "message Rpc_Status"),
        ("retry_info", 4, "message Rpc_RetryInfo"),
    ],
    "GetClientConfigurationRequest": [
        ("instance_name", 1, "string"),
        ("app_profile_id", 2, "string"),
    ],
    "GoAwayResponse": [
        ("reason", 1, "string"),
        ("description", 2, "string"),
        ("last_rpc_id_admitted", 3, "int64"),
    ],
    "HeartbeatResponse": [],
    "LoadBalancingOptions": [
        ("least_in_flight", 1, "message LoadBalancingOptions_LeastInFlight"),
        ("peak_ewma", 2, "message LoadBalancingOptions_PeakEwma"),
        ("random", 4, "message LoadBalancingOptions_Random"),
    ],
    "LoadBalancingOptions_LeastInFlight": [
        ("random_subset_size", 1, "int64"),
    ],
    "LoadBalancingOptions_PeakEwma": [
        ("random_subset_size", 1, "int64"),
    ],
    "LoadBalancingOptions_Random": [],
    "MaterializedViewRequest": [
        ("read_row", 1, "message SessionReadRowRequest"),
        ("read_rows", 2, "message SessionReadRowsRequest"),
    ],
    "MaterializedViewResponse": [
        ("read_row", 1, "message SessionReadRowResponse"),
        ("read_rows", 2, "message SessionReadRowsResponse"),
    ],
    "OpenAuthorizedViewRequest": [
        ("authorized_view_name", 1, "string"),
        ("app_profile_id", 2, "string"),
        ("permission", 3, "enum OpenAuthorizedViewRequest_Permission"),
    ],
    "OpenAuthorizedViewResponse": [],
    "OpenMaterializedViewRequest": [
        ("materialized_view_name", 1, "string"),
        ("app_profile_id", 2, "string"),
        ("permission", 3, "enum OpenMaterializedViewRequest_Permission"),
    ],
    "OpenMaterializedViewResponse": [],
    "OpenSessionRequest": [
        ("protocol_version", 1, "int64"),
        ("flags", 2, "message FeatureFlags"),
        ("consecutive_failed_connection_attempts", 3, "int64"),
        ("routing_cookie", 4, "bytes"),
        ("payload", 5, "bytes"),
    ],
    "OpenSessionResponse": [
        ("backend", 2, "message BackendIdentifier"),
        ("payload", 1, "bytes"),
    ],
    "OpenTableRequest": [
        ("table_name", 1, "string"),
        ("app_profile_id", 2, "string"),
        ("permission", 3, "enum OpenTableRequest_Permission"),
    ],
    "OpenTableResponse": [],
    "Rpc_BadRequest": [
        ("field_violations", 1, "repeated message Rpc_BadRequest_FieldViolation"),
    ],
    "Rpc_BadRequest_FieldViolation": [
        ("field", 1, "string"),
        ("description", 2, "string"),
        ("reason", 3, "string"),
        ("localized_message", 4, "message Rpc_LocalizedMessage"),
    ],
    "Rpc_DebugInfo": [
        ("stack_entries", 1, "repeated string"),
        ("detail", 2, "string"),
    ],
    "Rpc_ErrorInfo": [
        ("reason", 1, "string"),
        ("domain", 2, "string"),
        ("metadata", 3, "map string string"),
    ],
    "Rpc_Help": [
        ("links", 1, "repeated message Rpc_Help_Link"),
    ],
    "Rpc_Help_Link": [
        ("description", 1, "string"),
        ("url", 2, "string"),
    ],
    "Rpc_LocalizedMessage": [
        ("locale", 1, "string"),
        ("message", 2, "string"),
    ],
    "Rpc_PreconditionFailure": [
        ("violations", 1, "repeated message Rpc_PreconditionFailure_Violation"),
    ],
    "Rpc_PreconditionFailure_Violation": [
        ("type", 1, "string"),
        ("subject", 2, "string"),
        ("description", 3, "string"),
    ],
    "Rpc_QuotaFailure": [
        ("violations", 1, "repeated message Rpc_QuotaFailure_Violation"),
    ],
    "Rpc_QuotaFailure_Violation": [
        ("subject", 1, "string"),
        ("description", 2, "string"),
        ("api_service", 3, "string"),
        ("quota_metric", 4, "string"),
        ("quota_id", 5, "string"),
        ("quota_dimensions", 6, "map string string"),
        ("quota_value", 7, "int64"),
        ("future_quota_value", 8, "int64"),
    ],
    "Rpc_RequestInfo": [
        ("request_id", 1, "string"),
        ("serving_data", 2, "string"),
    ],
    "Rpc_ResourceInfo": [
        ("resource_type", 1, "string"),
        ("resource_name", 2, "string"),
        ("owner", 3, "string"),
        ("description", 4, "string"),
    ],
    "Rpc_RetryInfo": [
        ("retry_delay", 1, "message google.protobuf.Duration"),
    ],
    "Rpc_Status": [
        ("code", 1, "int32"),
        ("message", 2, "string"),
        ("details", 3, "repeated message google.protobuf.Any"),
    ],
    "SessionCheckAndMutateRowRequest": [
        ("key", 1, "bytes"),
        ("predicate_filter", 2, "message RowFilter"),
        ("true_mutations", 3, "repeated message Mutation"),
        ("false_mutations", 4, "repeated message Mutation"),
    ],
    "SessionCheckAndMutateRowResponse": [
        ("predicate_matched", 1, "bool"),
    ],
    "SessionClientConfiguration": [
        ("session_load", 1, "float"),
        ("session_diversion_configuration", 5, "message SessionDiversionConfiguration"),
        ("load_balancing_options", 2, "message LoadBalancingOptions"),
        ("channel_configuration", 3, "message SessionClientConfiguration_ChannelPoolConfiguration"),
        (
            "session_pool_configuration",
            4,
            "message SessionClientConfiguration_SessionPoolConfiguration",
        ),
    ],
    "SessionClientConfiguration_ChannelPoolConfiguration": [
        ("min_server_count", 1, "int32"),
        ("max_server_count", 2, "int32"),
        ("per_server_session_count", 3, "int32"),
        (
            "direct_access_with_fallback",
            4,
            "message SessionClientConfiguration_ChannelPoolConfiguration_DirectAccessWithFallback",
        ),
        (
            "direct_access_only",
            5,
            "message SessionClientConfiguration_ChannelPoolConfiguration_DirectAccessOnly",
        ),
        (
            "cloud_path_only",
            6,
            "message SessionClientConfiguration_ChannelPoolConfiguration_CloudPathOnly",
        ),
    ],
    "SessionClientConfiguration_ChannelPoolConfiguration_CloudPathOnly": [],
    "SessionClientConfiguration_ChannelPoolConfiguration_DirectAccessOnly": [],
    "SessionClientConfiguration_ChannelPoolConfiguration_DirectAccessWithFallback": [
        ("error_rate_threshold", 1, "float"),
        ("check_interval", 2, "message google.protobuf.Duration"),
    ],
    "SessionClientConfiguration_SessionPoolConfiguration": [
        ("headroom", 1, "float"),
        ("min_session_count", 2, "int32"),
        ("max_session_count", 3, "int32"),
        ("new_session_queue_length", 4, "int32"),
        ("new_session_creation_budget", 5, "int32"),
        ("new_session_creation_penalty", 6, "message google.protobuf.Duration"),
        ("soft_session_close_budget", 7, "int32"),
        ("consecutive_session_failure_threshold", 8, "int32"),
        ("load_balancing_options", 9, "message LoadBalancingOptions"),
    ],
    "SessionDiversionConfiguration": [
        ("global_diversion", 1, "message SessionScopeDiversionConfiguration"),
        ("per_scope_diversion", 2, "message SessionDiversionConfiguration_PerScopeDiversion"),
    ],
    "SessionDiversionConfiguration_PerScopeDiversion": [
        ("scope_diversions", 1, "map string message SessionScopeDiversionConfiguration"),
    ],
    "SessionMutateRowRequest": [
        ("key", 1, "bytes"),
        ("mutations", 2, "repeated message Mutation"),
    ],
    "SessionMutateRowResponse": [],
    "SessionMutateRowsRequest": [
        ("entries", 1, "repeated message SessionMutateRowsRequest_Entry"),
    ],
    "SessionMutateRowsRequest_Entry": [
        ("key", 1, "bytes"),
        ("mutations", 2, "repeated message Mutation"),
        ("idempotency", 3, "message Idempotency"),
    ],
    "SessionMutateRowsResponse": [
        ("entries", 1, "repeated message SessionMutateRowsResponse_Entry"),
        ("rate_limit_info", 2, "message SessionMutateRowsResponse_RateLimitInfo"),
    ],
    "SessionMutateRowsResponse_Entry": [
        ("index", 1, "int64"),
        ("status", 2, "message Rpc_Status"),
    ],
    "SessionMutateRowsResponse_RateLimitInfo": [
        ("period", 1, "message google.protobuf.Duration"),
        ("factor", 2, "double"),
    ],
    "SessionParametersResponse": [
        ("keep_alive", 1, "message google.protobuf.Duration"),
        ("softmax_streaming_prefetch_buffer_bytes", 2, "int32"),
    ],
    "SessionReadModifyWriteRowRequest": [
        ("key", 1, "bytes"),
        ("rules", 2, "repeated message ReadModifyWriteRule"),
    ],
    "SessionReadModifyWriteRowResponse": [
        ("row", 1, "message Row"),
    ],
    "SessionReadRowRequest": [
        ("key", 1, "bytes"),
        ("filter", 2, "message RowFilter"),
    ],
    "SessionReadRowResponse": [
        ("row", 1, "message Row"),
        ("stats", 2, "message RequestStats"),
    ],
    "SessionReadRowsRequest": [
        ("rows", 1, "message RowSet"),
        ("filter", 2, "message RowFilter"),
        ("rows_limit", 3, "int64"),
        ("reversed", 4, "bool"),
    ],
    "SessionReadRowsResponse": [
        ("row", 1, "repeated message Row"),
        ("stats", 2, "message RequestStats"),
    ],
    "SessionRefreshConfig": [
        ("optimized_open_request", 1, "message OpenSessionRequest"),
        ("metadata", 2, "repeated message SessionRefreshConfig_Metadata"),
    ],
    "SessionRefreshConfig_Metadata": [
        ("key", 1, "string"),
        ("value", 2, "bytes"),
    ],
    "SessionRequest": [
        ("open_session", 1, "message OpenSessionRequest"),
        ("close_session", 2, "message CloseSessionRequest"),
        ("virtual_rpc", 3, "message VirtualRpcRequest"),
        ("continue_virtual_rpc", 4, "message ContinueVirtualRpcRequest"),
        ("cancel_virtual_rpc", 5, "message CancelVirtualRpcRequest"),
    ],
    "SessionRequestStats": [
        ("backend_latency", 1, "message google.protobuf.Duration"),
    ],
    "SessionResponse": [
        ("open_session", 1, "message OpenSessionResponse"),
        ("virtual_rpc", 2, "message VirtualRpcResponse"),
        ("error", 3, "message ErrorResponse"),
        ("session_parameters", 4, "message SessionParametersResponse"),
        ("heartbeat", 5, "message HeartbeatResponse"),
        ("go_away", 6, "message GoAwayResponse"),
        ("session_refresh_config", 7, "message SessionRefreshConfig"),
    ],
    "SessionScopeDiversionConfiguration": [
        ("session_load", 1, "float"),
    ],
    "TableRequest": [
        ("read_row", 1, "message SessionReadRowRequest"),
        ("mutate_row", 2, "message SessionMutateRowRequest"),
        ("read_rows", 3, "message SessionReadRowsRequest"),
        ("check_and_mutate_row", 4, "message SessionCheckAndMutateRowRequest"),
        ("read_modify_write_row", 5, "message SessionReadModifyWriteRowRequest"),
        ("mutate_rows", 6, "message SessionMutateRowsRequest"),
    ],
    "TableResponse": [
        ("read_row", 1, "message SessionReadRowResponse"),
        ("mutate_row", 2, "message SessionMutateRowResponse"),
        ("read_rows", 3, "message SessionReadRowsResponse"),
        ("check_and_mutate_row", 4, "message SessionCheckAndMutateRowResponse"),
        ("read_modify_write_row", 5, "message SessionReadModifyWriteRowResponse"),
        ("mutate_rows", 6, "message SessionMutateRowsResponse"),
    ],
    "TelemetryConfiguration": [
        ("debug_tag_level", 1, "enum TelemetryConfiguration_Level"),
    ],
    "VirtualRpcRequest": [
        ("rpc_id", 1, "int64"),
        ("deadline", 2, "message google.protobuf.Duration"),
        ("metadata", 3, "message VirtualRpcRequest_Metadata"),
        ("payload", 4, "bytes"),
    ],
    "VirtualRpcRequest_Metadata": [
        ("attempt_number", 1, "int64"),
        ("attempt_start", 2, "message google.protobuf.Timestamp"),
        ("traceparent", 3, "string"),
        ("delay", 4, "message google.protobuf.Duration"),
    ],
    "VirtualRpcResponse": [
        ("rpc_id", 1, "int64"),
        ("cluster_info", 2, "message ClusterInformation"),
        ("stats", 4, "message SessionRequestStats"),
        ("payload", 3, "bytes"),
        ("has_more", 5, "bool"),
    ],
}

ENUMS: dict[str, list[tuple[str, int]]] = {
    "CloseSessionRequest_CloseSessionReason": [
        ("CLOSE_SESSION_REASON_UNSET", 0),
        ("CLOSE_SESSION_REASON_GOAWAY", 1),
        ("CLOSE_SESSION_REASON_ERROR", 2),
        ("CLOSE_SESSION_REASON_USER", 3),
        ("CLOSE_SESSION_REASON_DOWNSIZE", 4),
        ("CLOSE_SESSION_REASON_MISSED_HEARTBEAT", 5),
    ],
    "OpenAuthorizedViewRequest_Permission": [
        ("PERMISSION_UNSET", 0),
        ("PERMISSION_READ", 1),
        ("PERMISSION_WRITE", 2),
        ("PERMISSION_READ_WRITE", 3),
    ],
    "OpenMaterializedViewRequest_Permission": [
        ("PERMISSION_UNSET", 0),
        ("PERMISSION_READ", 1),
    ],
    "OpenTableRequest_Permission": [
        ("PERMISSION_UNSET", 0),
        ("PERMISSION_READ", 1),
        ("PERMISSION_WRITE", 2),
        ("PERMISSION_READ_WRITE", 3),
    ],
    "SessionType": [
        ("SESSION_TYPE_UNSET", 0),
        ("SESSION_TYPE_TABLE", 1),
        ("SESSION_TYPE_AUTHORIZED_VIEW", 2),
        ("SESSION_TYPE_MATERIALIZED_VIEW", 3),
        ("SESSION_TYPE_TEST", 9999),
    ],
    "TelemetryConfiguration_Level": [
        ("LEVEL_UNSPECIFIED", 0),
        ("DEBUG", 1),
        ("INFO", 2),
        ("WARN", 3),
        ("ERROR", 4),
    ],
}
