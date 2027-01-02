"""Message and enum tables of Cloud Logging (google.logging.v2) for the gRPC door.

Written from the published .proto files at github.com/googleapis/googleapis (commit
376e6be375320fe2b5c3539e2de10752406fff4b,
files google/logging/v2 (log_entry, logging, logging_config, logging_metrics), google/logging/type,
google/api/metric). Numbers and enum values are the published ones. Copies of other packages are
named
as in google_tables_monitor.py.

Not copied, so not served: the deprecated fields LogSink.output_version_format and LogMetric.version
(their enum values would clash with each other in one package), LogEntry.metadata, the label
value type of google.api.LabelDescriptor (its values clash with MetricDescriptor.ValueType in one
package), and the oneof of Distribution.BucketOptions, which is read as three optional fields.
"""

_TS = "message google.protobuf.Timestamp"
_MASK = "message google.protobuf.FieldMask"

LOG_MESSAGES: dict[str, list[tuple[str, int, str]]] = {
    "ListLogEntriesResponse": [
        ("entries", 1, "repeated message LogEntry"),
        ("next_page_token", 2, "string"),
    ],
    "LogEntry": [
        ("log_name", 12, "string"),
        ("resource", 8, "message Api_MonitoredResource"),
        ("proto_payload", 2, "message Protobuf_Any"),
        ("text_payload", 3, "string"),
        ("json_payload", 6, "message google.protobuf.Struct"),
        ("timestamp", 9, _TS),
        ("receive_timestamp", 24, _TS),
        ("severity", 10, "enum LoggingType_LogSeverity"),
        ("insert_id", 4, "string"),
        ("http_request", 7, "message LoggingType_HttpRequest"),
        ("labels", 11, "map string string"),
        ("operation", 15, "message LogEntryOperation"),
        ("trace", 22, "string"),
        ("span_id", 27, "string"),
        ("trace_sampled", 30, "bool"),
        ("source_location", 23, "message LogEntrySourceLocation"),
        ("split", 35, "message LogSplit"),
    ],
    "LogSplit": [
        ("uid", 1, "string"),
        ("index", 2, "int32"),
        ("total_splits", 3, "int32"),
    ],
    "LogEntrySourceLocation": [
        ("file", 1, "string"),
        ("line", 2, "int64"),
        ("function", 3, "string"),
    ],
    "LogEntryOperation": [
        ("id", 1, "string"),
        ("producer", 2, "string"),
        ("first", 3, "bool"),
        ("last", 4, "bool"),
    ],
    "LoggingType_HttpRequest": [
        ("request_method", 1, "string"),
        ("request_url", 2, "string"),
        ("request_size", 3, "int64"),
        ("status", 4, "int32"),
        ("response_size", 5, "int64"),
        ("user_agent", 6, "string"),
        ("remote_ip", 7, "string"),
        ("server_ip", 13, "string"),
        ("referer", 8, "string"),
        ("latency", 14, "message google.protobuf.Duration"),
        ("cache_lookup", 11, "bool"),
        ("cache_hit", 9, "bool"),
        ("cache_validated_with_origin_server", 10, "bool"),
        ("cache_fill_bytes", 12, "int64"),
        ("protocol", 15, "string"),
    ],
    "Protobuf_Any": [
        ("type_url", 1, "string"),
        ("value", 2, "bytes"),
    ],
    "Api_MonitoredResource": [
        ("type", 1, "string"),
        ("labels", 2, "map string string"),
    ],
    "ListLogEntriesRequest": [
        ("resource_names", 8, "repeated string"),
        ("filter", 2, "string"),
        ("order_by", 3, "string"),
        ("page_size", 4, "int32"),
        ("page_token", 5, "string"),
    ],
    "WriteLogEntriesResponse": [],
    "WriteLogEntriesRequest": [
        ("log_name", 1, "string"),
        ("resource", 2, "message Api_MonitoredResource"),
        ("labels", 3, "map string string"),
        ("entries", 4, "repeated message LogEntry"),
        ("partial_success", 5, "bool"),
        ("dry_run", 6, "bool"),
    ],
    # Tail: the request is the first message of the stream, the answer is one message (see
    # google_grpc).
    "TailLogEntriesRequest": [
        ("resource_names", 1, "repeated string"),
        ("filter", 2, "string"),
        ("buffer_window", 3, "message google.protobuf.Duration"),
    ],
    "TailLogEntriesResponse": [
        ("entries", 1, "repeated message LogEntry"),
        ("suppression_info", 2, "repeated message SuppressionInfo"),
    ],
    "SuppressionInfo": [
        ("reason", 1, "enum SuppressionInfo_Reason"),
        ("suppressed_count", 2, "int32"),
    ],
    # Sinks, exclusions, buckets, views and settings (ConfigServiceV2).
    "LogSink": [
        ("name", 1, "string"),
        ("destination", 3, "string"),
        ("filter", 5, "string"),
        ("description", 18, "string"),
        ("disabled", 19, "bool"),
        ("exclusions", 16, "repeated message LogExclusion"),
        ("writer_identity", 8, "string"),
        ("include_children", 9, "bool"),
        ("bigquery_options", 12, "message BigQueryOptions"),
        ("create_time", 13, _TS),
        ("update_time", 14, _TS),
    ],
    "BigQueryOptions": [
        ("use_partitioned_tables", 1, "bool"),
        ("uses_timestamp_column_partitioning", 3, "bool"),
    ],
    "LogExclusion": [
        ("name", 1, "string"),
        ("description", 2, "string"),
        ("filter", 3, "string"),
        ("disabled", 4, "bool"),
        ("create_time", 5, _TS),
        ("update_time", 6, _TS),
    ],
    "LogBucket": [
        ("name", 1, "string"),
        ("description", 3, "string"),
        ("create_time", 4, _TS),
        ("update_time", 5, _TS),
        ("retention_days", 11, "int32"),
        ("locked", 9, "bool"),
        ("lifecycle_state", 12, "enum LifecycleState"),
        ("analytics_enabled", 14, "bool"),
        ("restricted_fields", 15, "repeated string"),
        ("index_configs", 17, "repeated message IndexConfig"),
        ("cmek_settings", 19, "message CmekSettings"),
    ],
    "IndexConfig": [
        ("field_path", 1, "string"),
        ("type", 2, "enum IndexType"),
        ("create_time", 3, _TS),
    ],
    "CmekSettings": [
        ("name", 1, "string"),
        ("kms_key_name", 2, "string"),
        ("service_account_id", 3, "string"),
        ("kms_key_version_name", 4, "string"),
    ],
    "LogView": [
        ("name", 1, "string"),
        ("description", 3, "string"),
        ("create_time", 4, _TS),
        ("update_time", 5, _TS),
        ("filter", 7, "string"),
    ],
    "Settings": [
        ("name", 1, "string"),
        ("kms_key_name", 2, "string"),
        ("kms_service_account_id", 3, "string"),
        ("storage_location", 4, "string"),
        ("disable_default_sink", 5, "bool"),
    ],
    "ListSinksRequest": [
        ("parent", 1, "string"),
        ("page_token", 2, "string"),
        ("page_size", 3, "int32"),
    ],
    "ListSinksResponse": [
        ("sinks", 1, "repeated message LogSink"),
        ("next_page_token", 2, "string"),
    ],
    "GetSinkRequest": [("sink_name", 1, "string")],
    "CreateSinkRequest": [
        ("parent", 1, "string"),
        ("sink", 2, "message LogSink"),
        ("unique_writer_identity", 3, "bool"),
    ],
    "UpdateSinkRequest": [
        ("sink_name", 1, "string"),
        ("sink", 2, "message LogSink"),
        ("unique_writer_identity", 3, "bool"),
        ("update_mask", 4, _MASK),
    ],
    "DeleteSinkRequest": [("sink_name", 1, "string")],
    "ListExclusionsRequest": [
        ("parent", 1, "string"),
        ("page_token", 2, "string"),
        ("page_size", 3, "int32"),
    ],
    "ListExclusionsResponse": [
        ("exclusions", 1, "repeated message LogExclusion"),
        ("next_page_token", 2, "string"),
    ],
    "GetExclusionRequest": [("name", 1, "string")],
    "CreateExclusionRequest": [("parent", 1, "string"), ("exclusion", 2, "message LogExclusion")],
    "UpdateExclusionRequest": [
        ("name", 1, "string"),
        ("exclusion", 2, "message LogExclusion"),
        ("update_mask", 3, _MASK),
    ],
    "DeleteExclusionRequest": [("name", 1, "string")],
    "ListBucketsRequest": [
        ("parent", 1, "string"),
        ("page_token", 2, "string"),
        ("page_size", 3, "int32"),
    ],
    "ListBucketsResponse": [
        ("buckets", 1, "repeated message LogBucket"),
        ("next_page_token", 2, "string"),
    ],
    "GetBucketRequest": [("name", 1, "string")],
    "CreateBucketRequest": [
        ("parent", 1, "string"),
        ("bucket_id", 2, "string"),
        ("bucket", 3, "message LogBucket"),
    ],
    "UpdateBucketRequest": [
        ("name", 1, "string"),
        ("bucket", 2, "message LogBucket"),
        ("update_mask", 4, _MASK),
    ],
    "DeleteBucketRequest": [("name", 1, "string")],
    "UndeleteBucketRequest": [("name", 1, "string")],
    "ListViewsRequest": [
        ("parent", 1, "string"),
        ("page_token", 2, "string"),
        ("page_size", 3, "int32"),
    ],
    "ListViewsResponse": [
        ("views", 1, "repeated message LogView"),
        ("next_page_token", 2, "string"),
    ],
    "GetViewRequest": [("name", 1, "string")],
    "CreateViewRequest": [
        ("parent", 1, "string"),
        ("view_id", 2, "string"),
        ("view", 3, "message LogView"),
    ],
    "UpdateViewRequest": [
        ("name", 1, "string"),
        ("view", 2, "message LogView"),
        ("update_mask", 4, _MASK),
    ],
    "DeleteViewRequest": [("name", 1, "string")],
    "GetSettingsRequest": [("name", 1, "string")],
    "UpdateSettingsRequest": [
        ("name", 1, "string"),
        ("settings", 2, "message Settings"),
        ("update_mask", 3, _MASK),
    ],
    "GetCmekSettingsRequest": [("name", 1, "string")],
    "UpdateCmekSettingsRequest": [
        ("name", 1, "string"),
        ("cmek_settings", 2, "message CmekSettings"),
        ("update_mask", 3, _MASK),
    ],
    # Log-based metrics (MetricsServiceV2).
    "LogMetric": [
        ("name", 1, "string"),
        ("description", 2, "string"),
        ("filter", 3, "string"),
        ("disabled", 12, "bool"),
        ("bucket_name", 13, "string"),
        ("metric_descriptor", 5, "message Api_MetricDescriptor"),
        ("value_extractor", 6, "string"),
        ("label_extractors", 7, "map string string"),
        ("bucket_options", 8, "message Api_Distribution_BucketOptions"),
        ("create_time", 9, _TS),
        ("update_time", 10, _TS),
    ],
    "ListLogMetricsRequest": [
        ("parent", 1, "string"),
        ("page_token", 2, "string"),
        ("page_size", 3, "int32"),
    ],
    "ListLogMetricsResponse": [
        ("metrics", 1, "repeated message LogMetric"),
        ("next_page_token", 2, "string"),
    ],
    "GetLogMetricRequest": [("metric_name", 1, "string")],
    "CreateLogMetricRequest": [("parent", 1, "string"), ("metric", 2, "message LogMetric")],
    "UpdateLogMetricRequest": [("metric_name", 1, "string"), ("metric", 2, "message LogMetric")],
    "DeleteLogMetricRequest": [("metric_name", 1, "string")],
    # Copies of google.api messages that a log-based metric holds.
    "Api_MetricDescriptor": [
        ("name", 1, "string"),
        ("type", 8, "string"),
        ("labels", 2, "repeated message Api_LabelDescriptor"),
        ("metric_kind", 3, "enum Api_MetricDescriptor_MetricKind"),
        ("value_type", 4, "enum Api_MetricDescriptor_ValueType"),
        ("unit", 5, "string"),
        ("description", 6, "string"),
        ("display_name", 7, "string"),
    ],
    "Api_LabelDescriptor": [
        ("key", 1, "string"),
        ("description", 3, "string"),
    ],
    "Api_Distribution_BucketOptions": [
        ("linear_buckets", 1, "message Api_Distribution_BucketOptions_Linear"),
        ("exponential_buckets", 2, "message Api_Distribution_BucketOptions_Exponential"),
        ("explicit_buckets", 3, "message Api_Distribution_BucketOptions_Explicit"),
    ],
    "Api_Distribution_BucketOptions_Linear": [
        ("num_finite_buckets", 1, "int32"),
        ("width", 2, "double"),
        ("offset", 3, "double"),
    ],
    "Api_Distribution_BucketOptions_Exponential": [
        ("num_finite_buckets", 1, "int32"),
        ("growth_factor", 2, "double"),
        ("scale", 3, "double"),
    ],
    "Api_Distribution_BucketOptions_Explicit": [
        ("bounds", 1, "repeated double"),
    ],
}
LOG_ENUMS: dict[str, list[tuple[str, int]]] = {
    "LoggingType_LogSeverity": [
        ("DEFAULT", 0),
        ("DEBUG", 100),
        ("INFO", 200),
        ("NOTICE", 300),
        ("WARNING", 400),
        ("ERROR", 500),
        ("CRITICAL", 600),
        ("ALERT", 700),
        ("EMERGENCY", 800),
    ],
    "SuppressionInfo_Reason": [
        ("REASON_UNSPECIFIED", 0),
        ("RATE_LIMIT", 1),
        ("NOT_CONSUMED", 2),
    ],
    "LifecycleState": [
        ("LIFECYCLE_STATE_UNSPECIFIED", 0),
        ("ACTIVE", 1),
        ("DELETE_REQUESTED", 2),
        ("UPDATING", 3),
        ("CREATING", 4),
        ("FAILED", 5),
    ],
    "IndexType": [
        ("INDEX_TYPE_UNSPECIFIED", 0),
        ("INDEX_TYPE_STRING", 1),
        ("INDEX_TYPE_INTEGER", 2),
    ],
    "Api_MetricDescriptor_MetricKind": [
        ("METRIC_KIND_UNSPECIFIED", 0),
        ("GAUGE", 1),
        ("DELTA", 2),
        ("CUMULATIVE", 3),
    ],
    "Api_MetricDescriptor_ValueType": [
        ("VALUE_TYPE_UNSPECIFIED", 0),
        ("BOOL", 1),
        ("INT64", 2),
        ("DOUBLE", 3),
        ("STRING", 4),
        ("DISTRIBUTION", 5),
        ("MONEY", 6),
    ],
}
