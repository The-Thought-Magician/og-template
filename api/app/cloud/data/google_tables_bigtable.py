"""Data tables of google.bigtable.v2.

Written from the published .proto files at the commit named in SOURCE_COMMIT, by a short
script, never typed by hand. Numbers, names and enum values are the published ones. Nested
types are named Outer_Inner. Copies of other Google files carry a prefix (Iam_, Rpc_,
Longrunning_, Gtype_). messages.build reads these tables; app/cloud/grpc/bigtable.py uses them.
"""

SOURCE_COMMIT = "376e6be375320fe2b5c3539e2de10752406fff4b"

MESSAGES: dict[str, list[tuple[str, int, str]]] = {
    "ArrayValue": [
        ("values", 1, "repeated message Value"),
    ],
    "Cell": [
        ("timestamp_micros", 1, "int64"),
        ("value", 2, "bytes"),
        ("labels", 3, "repeated string"),
    ],
    "CheckAndMutateRowRequest": [
        ("table_name", 1, "string"),
        ("authorized_view_name", 9, "string"),
        ("app_profile_id", 7, "string"),
        ("row_key", 2, "bytes"),
        ("predicate_filter", 6, "message RowFilter"),
        ("true_mutations", 4, "repeated message Mutation"),
        ("false_mutations", 5, "repeated message Mutation"),
    ],
    "CheckAndMutateRowResponse": [
        ("predicate_matched", 1, "bool"),
    ],
    "Column": [
        ("qualifier", 1, "bytes"),
        ("cells", 2, "repeated message Cell"),
    ],
    "ColumnMetadata": [
        ("name", 1, "string"),
        ("type", 2, "message Type"),
    ],
    "ColumnRange": [
        ("family_name", 1, "string"),
        ("start_qualifier_closed", 2, "bytes"),
        ("start_qualifier_open", 3, "bytes"),
        ("end_qualifier_closed", 4, "bytes"),
        ("end_qualifier_open", 5, "bytes"),
    ],
    "ExecuteQueryRequest": [
        ("instance_name", 1, "string"),
        ("app_profile_id", 2, "string"),
        ("query", 3, "string"),
        ("prepared_query", 9, "bytes"),
        ("proto_format", 4, "message ProtoFormat"),
        ("resume_token", 8, "bytes"),
        ("params", 7, "map string message Value"),
        ("view_parameters", 12, "map string message Value"),
    ],
    "ExecuteQueryResponse": [
        ("metadata", 1, "message ResultSetMetadata"),
        ("results", 2, "message PartialResultSet"),
    ],
    "Family": [
        ("name", 1, "string"),
        ("columns", 2, "repeated message Column"),
    ],
    "FeatureFlags": [
        ("reverse_scans", 1, "bool"),
        ("mutate_rows_rate_limit", 3, "bool"),
        ("mutate_rows_rate_limit2", 5, "bool"),
        ("last_scanned_row_responses", 4, "bool"),
        ("routing_cookie", 6, "bool"),
        ("retry_info", 7, "bool"),
        ("client_side_metrics_enabled", 8, "bool"),
        ("traffic_director_enabled", 9, "bool"),
        ("direct_access_requested", 10, "bool"),
        ("peer_info", 11, "bool"),
        ("sessions_compatible", 12, "bool"),
        ("sessions_required", 13, "bool"),
        ("microsecond_timestamp", 14, "bool"),
    ],
    "FullReadStatsView": [
        ("read_iteration_stats", 1, "message ReadIterationStats"),
        ("request_latency_stats", 2, "message RequestLatencyStats"),
    ],
    "GenerateInitialChangeStreamPartitionsRequest": [
        ("table_name", 1, "string"),
        ("app_profile_id", 2, "string"),
    ],
    "GenerateInitialChangeStreamPartitionsResponse": [
        ("partition", 1, "message StreamPartition"),
    ],
    "Gtype_Date": [
        ("year", 1, "int32"),
        ("month", 2, "int32"),
        ("day", 3, "int32"),
    ],
    "Idempotency": [
        ("token", 1, "bytes"),
        ("start_time", 2, "message google.protobuf.Timestamp"),
    ],
    "MutateRowRequest": [
        ("table_name", 1, "string"),
        ("authorized_view_name", 6, "string"),
        ("app_profile_id", 4, "string"),
        ("row_key", 2, "bytes"),
        ("mutations", 3, "repeated message Mutation"),
        ("idempotency", 8, "message Idempotency"),
    ],
    "MutateRowResponse": [],
    "MutateRowsRequest": [
        ("table_name", 1, "string"),
        ("authorized_view_name", 5, "string"),
        ("app_profile_id", 3, "string"),
        ("entries", 2, "repeated message MutateRowsRequest_Entry"),
    ],
    "MutateRowsRequest_Entry": [
        ("row_key", 1, "bytes"),
        ("mutations", 2, "repeated message Mutation"),
        ("idempotency", 3, "message Idempotency"),
    ],
    "MutateRowsResponse": [
        ("entries", 1, "repeated message MutateRowsResponse_Entry"),
        ("rate_limit_info", 3, "message RateLimitInfo"),
    ],
    "MutateRowsResponse_Entry": [
        ("index", 1, "int64"),
        ("status", 2, "message Rpc_Status"),
    ],
    "Mutation": [
        ("set_cell", 1, "message Mutation_SetCell"),
        ("add_to_cell", 5, "message Mutation_AddToCell"),
        ("merge_to_cell", 6, "message Mutation_MergeToCell"),
        ("delete_from_column", 2, "message Mutation_DeleteFromColumn"),
        ("delete_from_family", 3, "message Mutation_DeleteFromFamily"),
        ("delete_from_row", 4, "message Mutation_DeleteFromRow"),
        ("timestamp_origin", 7, "enum Mutation_TimestampOrigin"),
    ],
    "Mutation_AddToCell": [
        ("family_name", 1, "string"),
        ("column_qualifier", 2, "message Value"),
        ("timestamp", 3, "message Value"),
        ("input", 4, "message Value"),
    ],
    "Mutation_DeleteFromColumn": [
        ("family_name", 1, "string"),
        ("column_qualifier", 2, "bytes"),
        ("time_range", 3, "message TimestampRange"),
    ],
    "Mutation_DeleteFromFamily": [
        ("family_name", 1, "string"),
    ],
    "Mutation_DeleteFromRow": [],
    "Mutation_MergeToCell": [
        ("family_name", 1, "string"),
        ("column_qualifier", 2, "message Value"),
        ("timestamp", 3, "message Value"),
        ("input", 4, "message Value"),
    ],
    "Mutation_SetCell": [
        ("family_name", 1, "string"),
        ("column_qualifier", 2, "bytes"),
        ("timestamp_micros", 3, "int64"),
        ("value", 4, "bytes"),
    ],
    "PartialResultSet": [
        ("proto_rows_batch", 3, "message ProtoRowsBatch"),
        ("batch_checksum", 6, "uint32"),
        ("resume_token", 5, "bytes"),
        ("reset", 7, "bool"),
        ("estimated_batch_size", 4, "int32"),
    ],
    "PingAndWarmRequest": [
        ("name", 1, "string"),
        ("app_profile_id", 2, "string"),
    ],
    "PingAndWarmResponse": [],
    "PrepareQueryRequest": [
        ("instance_name", 1, "string"),
        ("app_profile_id", 2, "string"),
        ("query", 3, "string"),
        ("proto_format", 4, "message ProtoFormat"),
        ("param_types", 6, "map string message Type"),
    ],
    "PrepareQueryResponse": [
        ("metadata", 1, "message ResultSetMetadata"),
        ("prepared_query", 2, "bytes"),
        ("valid_until", 3, "message google.protobuf.Timestamp"),
    ],
    "ProtoFormat": [],
    "ProtoRows": [
        ("values", 2, "repeated message Value"),
    ],
    "ProtoRowsBatch": [
        ("batch_data", 1, "bytes"),
    ],
    "ProtoSchema": [
        ("columns", 1, "repeated message ColumnMetadata"),
    ],
    "RateLimitInfo": [
        ("period", 1, "message google.protobuf.Duration"),
        ("factor", 2, "double"),
    ],
    "ReadChangeStreamRequest": [
        ("table_name", 1, "string"),
        ("app_profile_id", 2, "string"),
        ("partition", 3, "message StreamPartition"),
        ("start_time", 4, "message google.protobuf.Timestamp"),
        ("continuation_tokens", 6, "message StreamContinuationTokens"),
        ("end_time", 5, "message google.protobuf.Timestamp"),
        ("heartbeat_duration", 7, "message google.protobuf.Duration"),
    ],
    "ReadChangeStreamResponse": [
        ("data_change", 1, "message ReadChangeStreamResponse_DataChange"),
        ("heartbeat", 2, "message ReadChangeStreamResponse_Heartbeat"),
        ("close_stream", 3, "message ReadChangeStreamResponse_CloseStream"),
    ],
    "ReadChangeStreamResponse_CloseStream": [
        ("status", 1, "message Rpc_Status"),
        ("continuation_tokens", 2, "repeated message StreamContinuationToken"),
        ("new_partitions", 3, "repeated message StreamPartition"),
    ],
    "ReadChangeStreamResponse_DataChange": [
        ("type", 1, "enum ReadChangeStreamResponse_DataChange_Type"),
        ("source_cluster_id", 2, "string"),
        ("row_key", 3, "bytes"),
        ("commit_timestamp", 4, "message google.protobuf.Timestamp"),
        ("tiebreaker", 5, "int32"),
        ("chunks", 6, "repeated message ReadChangeStreamResponse_MutationChunk"),
        ("done", 8, "bool"),
        ("token", 9, "string"),
        ("estimated_low_watermark", 10, "message google.protobuf.Timestamp"),
    ],
    "ReadChangeStreamResponse_Heartbeat": [
        ("continuation_token", 1, "message StreamContinuationToken"),
        ("estimated_low_watermark", 2, "message google.protobuf.Timestamp"),
    ],
    "ReadChangeStreamResponse_MutationChunk": [
        ("chunk_info", 1, "message ReadChangeStreamResponse_MutationChunk_ChunkInfo"),
        ("mutation", 2, "message Mutation"),
    ],
    "ReadChangeStreamResponse_MutationChunk_ChunkInfo": [
        ("chunked_value_size", 1, "int32"),
        ("chunked_value_offset", 2, "int32"),
        ("last_chunk", 3, "bool"),
    ],
    "ReadIterationStats": [
        ("rows_seen_count", 1, "int64"),
        ("rows_returned_count", 2, "int64"),
        ("cells_seen_count", 3, "int64"),
        ("cells_returned_count", 4, "int64"),
    ],
    "ReadModifyWriteRowRequest": [
        ("table_name", 1, "string"),
        ("authorized_view_name", 6, "string"),
        ("app_profile_id", 4, "string"),
        ("row_key", 2, "bytes"),
        ("rules", 3, "repeated message ReadModifyWriteRule"),
    ],
    "ReadModifyWriteRowResponse": [
        ("row", 1, "message Row"),
    ],
    "ReadModifyWriteRule": [
        ("family_name", 1, "string"),
        ("column_qualifier", 2, "bytes"),
        ("append_value", 3, "bytes"),
        ("increment_amount", 4, "int64"),
    ],
    "ReadRowsRequest": [
        ("table_name", 1, "string"),
        ("authorized_view_name", 9, "string"),
        ("materialized_view_name", 11, "string"),
        ("app_profile_id", 5, "string"),
        ("rows", 2, "message RowSet"),
        ("filter", 3, "message RowFilter"),
        ("rows_limit", 4, "int64"),
        ("request_stats_view", 6, "enum ReadRowsRequest_RequestStatsView"),
        ("reversed", 7, "bool"),
    ],
    "ReadRowsResponse": [
        ("chunks", 1, "repeated message ReadRowsResponse_CellChunk"),
        ("last_scanned_row_key", 2, "bytes"),
        ("request_stats", 3, "message RequestStats"),
    ],
    "ReadRowsResponse_CellChunk": [
        ("row_key", 1, "bytes"),
        ("family_name", 2, "message google.protobuf.StringValue"),
        ("qualifier", 3, "message google.protobuf.BytesValue"),
        ("timestamp_micros", 4, "int64"),
        ("labels", 5, "repeated string"),
        ("value", 6, "bytes"),
        ("value_size", 7, "int32"),
        ("reset_row", 8, "bool"),
        ("commit_row", 9, "bool"),
    ],
    "RequestLatencyStats": [
        ("frontend_server_latency", 1, "message google.protobuf.Duration"),
    ],
    "RequestStats": [
        ("full_read_stats_view", 1, "message FullReadStatsView"),
    ],
    "ResultSetMetadata": [
        ("proto_schema", 1, "message ProtoSchema"),
    ],
    "Row": [
        ("key", 1, "bytes"),
        ("families", 2, "repeated message Family"),
    ],
    "RowFilter": [
        ("chain", 1, "message RowFilter_Chain"),
        ("interleave", 2, "message RowFilter_Interleave"),
        ("condition", 3, "message RowFilter_Condition"),
        ("sink", 16, "bool"),
        ("pass_all_filter", 17, "bool"),
        ("block_all_filter", 18, "bool"),
        ("row_key_regex_filter", 4, "bytes"),
        ("row_sample_filter", 14, "double"),
        ("family_name_regex_filter", 5, "string"),
        ("column_qualifier_regex_filter", 6, "bytes"),
        ("column_range_filter", 7, "message ColumnRange"),
        ("timestamp_range_filter", 8, "message TimestampRange"),
        ("value_regex_filter", 9, "bytes"),
        ("value_range_filter", 15, "message ValueRange"),
        ("cells_per_row_offset_filter", 10, "int32"),
        ("cells_per_row_limit_filter", 11, "int32"),
        ("cells_per_column_limit_filter", 12, "int32"),
        ("strip_value_transformer", 13, "bool"),
        ("apply_label_transformer", 19, "string"),
        ("value_bitmask_filter", 20, "message ValueBitmask"),
    ],
    "RowFilter_Chain": [
        ("filters", 1, "repeated message RowFilter"),
    ],
    "RowFilter_Condition": [
        ("predicate_filter", 1, "message RowFilter"),
        ("true_filter", 2, "message RowFilter"),
        ("false_filter", 3, "message RowFilter"),
    ],
    "RowFilter_Interleave": [
        ("filters", 1, "repeated message RowFilter"),
    ],
    "RowRange": [
        ("start_key_closed", 1, "bytes"),
        ("start_key_open", 2, "bytes"),
        ("end_key_open", 3, "bytes"),
        ("end_key_closed", 4, "bytes"),
    ],
    "RowSet": [
        ("row_keys", 1, "repeated bytes"),
        ("row_ranges", 2, "repeated message RowRange"),
    ],
    "Rpc_Status": [
        ("code", 1, "int32"),
        ("message", 2, "string"),
        ("details", 3, "repeated message google.protobuf.Any"),
    ],
    "SampleRowKeysRequest": [
        ("table_name", 1, "string"),
        ("authorized_view_name", 4, "string"),
        ("materialized_view_name", 5, "string"),
        ("app_profile_id", 2, "string"),
        ("row_range", 6, "message RowRange"),
    ],
    "SampleRowKeysResponse": [
        ("row_key", 1, "bytes"),
        ("offset_bytes", 2, "int64"),
    ],
    "StreamContinuationToken": [
        ("partition", 1, "message StreamPartition"),
        ("token", 2, "string"),
    ],
    "StreamContinuationTokens": [
        ("tokens", 1, "repeated message StreamContinuationToken"),
    ],
    "StreamPartition": [
        ("row_range", 1, "message RowRange"),
    ],
    "TimestampRange": [
        ("start_timestamp_micros", 1, "int64"),
        ("end_timestamp_micros", 2, "int64"),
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
    "Type_Bytes_Encoding_Raw": [
        ("escape_nulls", 1, "bool"),
    ],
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
    "Type_String_Encoding_Utf8Bytes": [
        ("null_escape_char", 1, "string"),
    ],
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
    "Value": [
        ("type", 7, "message Type"),
        ("raw_value", 8, "bytes"),
        ("raw_timestamp_micros", 9, "int64"),
        ("bytes_value", 2, "bytes"),
        ("string_value", 3, "string"),
        ("int_value", 6, "int64"),
        ("bool_value", 10, "bool"),
        ("float_value", 11, "double"),
        ("timestamp_value", 12, "message google.protobuf.Timestamp"),
        ("date_value", 13, "message Gtype_Date"),
        ("array_value", 4, "message ArrayValue"),
    ],
    "ValueBitmask": [
        ("mask", 1, "bytes"),
    ],
    "ValueRange": [
        ("start_value_closed", 1, "bytes"),
        ("start_value_open", 2, "bytes"),
        ("end_value_closed", 3, "bytes"),
        ("end_value_open", 4, "bytes"),
    ],
}

ENUMS: dict[str, list[tuple[str, int]]] = {
    "Mutation_TimestampOrigin": [
        ("TIMESTAMP_ORIGIN_UNSPECIFIED", 0),
        ("USER_SPECIFIED", 1),
        ("CLIENT_AUTO_GENERATED", 2),
    ],
    "ReadChangeStreamResponse_DataChange_Type": [
        ("TYPE_UNSPECIFIED", 0),
        ("USER", 1),
        ("GARBAGE_COLLECTION", 2),
        ("CONTINUATION", 3),
    ],
    "ReadRowsRequest_RequestStatsView": [
        ("REQUEST_STATS_VIEW_UNSPECIFIED", 0),
        ("REQUEST_STATS_NONE", 1),
        ("REQUEST_STATS_FULL", 2),
    ],
}
