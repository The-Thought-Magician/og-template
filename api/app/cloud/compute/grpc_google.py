"""The gRPC services of Cloud Run v2 that the containers part answers, served over real gRPC.

Each call is turned into the REST call it means (`form`) and answered by the same code as the JSON
door (google_containers.answer), so the key checks, the switches, the answers and the refusals are
the door's own. A refusal ends the call with the status of its HTTP code, as calls.py maps it. A
name that is not of the shape its method takes, as the .proto files give it, is NOT_FOUND, as an
unknown path is for the door. The IAM methods are mapped to their REST calls too, and get the
door's refusal.

google.longrunning.Operations is in the table but not served here: one handler in
app/cloud/grpc/operations.py answers it for every part. The handlers are made here, not by
calls.service, because an operation's metadata and response are Any fields, which
rest.message_of packs.

The tables are written from the .proto files of googleapis at their master branch, read on
2027-01-02: google/cloud/run/v2, google/longrunning/operations.proto, google/iam/v1,
google/rpc/status.proto, google/type/expr.proto and google/api/launch_stage.proto. A nested message
or enum is named Outer_Inner, and all are built in the Cloud Run package.
"""

import re
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from functools import cache
from typing import Any, Final
from urllib.parse import quote, urlencode

import grpc
from google.protobuf import json_format
from google.protobuf.message import Message
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.cloud.call import Refused
from app.cloud.compute import google_containers
from app.cloud.compute.google_containers_names import TYPE_URL
from app.cloud.grpc import calls, messages, rest
from app.config import Settings

RUN = "google.cloud.run.v2"
GOOGLEAPIS = "https://github.com/googleapis/googleapis/blob/master/google/"
LRO = "google.longrunning.Operation"

# service name -> (address of its .proto, ((method, request, response), ...))
SERVICES: Final[dict[str, tuple[str, tuple[tuple[str, str, str], ...]]]] = {
    "google.cloud.run.v2.Executions": (
        GOOGLEAPIS + "cloud/run/v2/execution.proto",
        (
            ("GetExecution", "GetExecutionRequest", "Execution"),
            ("ListExecutions", "ListExecutionsRequest", "ListExecutionsResponse"),
            ("DeleteExecution", "DeleteExecutionRequest", LRO),
            ("CancelExecution", "CancelExecutionRequest", LRO),
        ),
    ),
    "google.cloud.run.v2.Jobs": (
        GOOGLEAPIS + "cloud/run/v2/job.proto",
        (
            ("CreateJob", "CreateJobRequest", LRO),
            ("GetJob", "GetJobRequest", "Job"),
            ("ListJobs", "ListJobsRequest", "ListJobsResponse"),
            ("UpdateJob", "UpdateJobRequest", LRO),
            ("DeleteJob", "DeleteJobRequest", LRO),
            ("RunJob", "RunJobRequest", LRO),
            ("GetIamPolicy", "GetIamPolicyRequest", "Policy"),
            ("SetIamPolicy", "SetIamPolicyRequest", "Policy"),
            ("TestIamPermissions", "TestIamPermissionsRequest", "TestIamPermissionsResponse"),
        ),
    ),
    "google.longrunning.Operations": (
        GOOGLEAPIS + "longrunning/operations.proto",
        (
            ("ListOperations", "ListOperationsRequest", "ListOperationsResponse"),
            ("GetOperation", "GetOperationRequest", LRO),
            ("DeleteOperation", "DeleteOperationRequest", "google.protobuf.Empty"),
            ("CancelOperation", "CancelOperationRequest", "google.protobuf.Empty"),
            ("WaitOperation", "WaitOperationRequest", LRO),
        ),
    ),
    "google.cloud.run.v2.Revisions": (
        GOOGLEAPIS + "cloud/run/v2/revision.proto",
        (
            ("GetRevision", "GetRevisionRequest", "Revision"),
            ("ListRevisions", "ListRevisionsRequest", "ListRevisionsResponse"),
            ("DeleteRevision", "DeleteRevisionRequest", LRO),
        ),
    ),
    "google.cloud.run.v2.Services": (
        GOOGLEAPIS + "cloud/run/v2/service.proto",
        (
            ("CreateService", "CreateServiceRequest", LRO),
            ("GetService", "GetServiceRequest", "Service"),
            ("ListServices", "ListServicesRequest", "ListServicesResponse"),
            ("UpdateService", "UpdateServiceRequest", LRO),
            ("DeleteService", "DeleteServiceRequest", LRO),
            ("GetIamPolicy", "GetIamPolicyRequest", "Policy"),
            ("SetIamPolicy", "SetIamPolicyRequest", "Policy"),
            ("TestIamPermissions", "TestIamPermissionsRequest", "TestIamPermissionsResponse"),
        ),
    ),
    "google.cloud.run.v2.Tasks": (
        GOOGLEAPIS + "cloud/run/v2/task.proto",
        (
            ("GetTask", "GetTaskRequest", "Task"),
            ("ListTasks", "ListTasksRequest", "ListTasksResponse"),
        ),
    ),
    "google.cloud.run.v2.WorkerPools": (
        GOOGLEAPIS + "cloud/run/v2/worker_pool.proto",
        (
            ("CreateWorkerPool", "CreateWorkerPoolRequest", LRO),
            ("GetWorkerPool", "GetWorkerPoolRequest", "WorkerPool"),
            ("ListWorkerPools", "ListWorkerPoolsRequest", "ListWorkerPoolsResponse"),
            ("UpdateWorkerPool", "UpdateWorkerPoolRequest", LRO),
            ("DeleteWorkerPool", "DeleteWorkerPoolRequest", LRO),
            ("GetIamPolicy", "GetIamPolicyRequest", "Policy"),
            ("SetIamPolicy", "SetIamPolicyRequest", "Policy"),
            ("TestIamPermissions", "TestIamPermissionsRequest", "TestIamPermissionsResponse"),
        ),
    ),
}

# name -> ((field name, number, type), ...), as app/cloud/grpc/messages.py reads them
MESSAGES: Final[dict[str, tuple[tuple[str, int, str], ...]]] = {
    "AmbientNetworking": (
        ("enabled", 1, "optional bool"),
        ("ambient_scope", 2, "enum AmbientScope"),
    ),
    "AuditConfig": (
        ("service", 1, "string"),
        ("audit_log_configs", 3, "repeated message AuditLogConfig"),
    ),
    "AuditLogConfig": (
        ("log_type", 1, "enum AuditLogConfig_LogType"),
        ("exempted_members", 2, "repeated string"),
    ),
    "BinaryAuthorization": (
        ("use_default", 1, "bool"),
        ("policy", 3, "string"),
        ("breakglass_justification", 2, "string"),
    ),
    "Binding": (
        ("role", 1, "string"),
        ("members", 2, "repeated string"),
        ("condition", 3, "message Expr"),
    ),
    "BuildConfig": (
        ("name", 1, "string"),
        ("source_location", 2, "string"),
        ("function_target", 3, "string"),
        ("image_uri", 4, "string"),
        ("base_image", 5, "string"),
        ("enable_automatic_updates", 6, "bool"),
        ("worker_pool", 7, "string"),
        ("environment_variables", 8, "map string string"),
        ("service_account", 9, "string"),
    ),
    "BuildInfo": (
        ("function_target", 1, "string"),
        ("source_location", 2, "string"),
    ),
    "CancelExecutionRequest": (
        ("name", 1, "string"),
        ("validate_only", 2, "bool"),
        ("etag", 3, "string"),
    ),
    "CancelOperationRequest": (("name", 1, "string"),),
    "CloudSqlInstance": (("instances", 1, "repeated string"),),
    "Condition": (
        ("type", 1, "string"),
        ("state", 2, "enum Condition_State"),
        ("message", 3, "string"),
        ("last_transition_time", 4, "message google.protobuf.Timestamp"),
        ("severity", 5, "enum Condition_Severity"),
        ("reason", 6, "enum Condition_CommonReason"),
        ("revision_reason", 9, "enum Condition_RevisionReason"),
        ("execution_reason", 11, "enum Condition_ExecutionReason"),
        ("instance_reason", 12, "enum Condition_InstanceReason"),
    ),
    "Container": (
        ("name", 1, "string"),
        ("image", 2, "string"),
        ("source_code", 17, "message SourceCode"),
        ("command", 3, "repeated string"),
        ("args", 4, "repeated string"),
        ("env", 5, "repeated message EnvVar"),
        ("resources", 6, "message ResourceRequirements"),
        ("ports", 7, "repeated message ContainerPort"),
        ("volume_mounts", 8, "repeated message VolumeMount"),
        ("working_dir", 9, "string"),
        ("liveness_probe", 10, "message Probe"),
        ("startup_probe", 11, "message Probe"),
        ("readiness_probe", 14, "message Probe"),
        ("depends_on", 12, "repeated string"),
        ("base_image_uri", 13, "string"),
        ("build_info", 15, "message BuildInfo"),
        ("sandbox_launcher", 22, "optional bool"),
    ),
    "ContainerPort": (
        ("name", 1, "string"),
        ("container_port", 3, "int32"),
    ),
    "ContainerStatus": (
        ("name", 1, "string"),
        ("image_digest", 2, "string"),
    ),
    "CpuScaling": (("cpu_utilization", 1, "optional float"),),
    "CreateJobRequest": (
        ("parent", 1, "string"),
        ("job", 2, "message Job"),
        ("job_id", 3, "string"),
        ("validate_only", 4, "bool"),
    ),
    "CreateServiceRequest": (
        ("parent", 1, "string"),
        ("service", 2, "message Service"),
        ("service_id", 3, "string"),
        ("validate_only", 4, "bool"),
    ),
    "CreateWorkerPoolRequest": (
        ("parent", 1, "string"),
        ("worker_pool", 2, "message WorkerPool"),
        ("worker_pool_id", 3, "string"),
        ("validate_only", 4, "bool"),
    ),
    "DeleteExecutionRequest": (
        ("name", 1, "string"),
        ("validate_only", 2, "bool"),
        ("etag", 3, "string"),
    ),
    "DeleteJobRequest": (
        ("name", 1, "string"),
        ("validate_only", 3, "bool"),
        ("etag", 4, "string"),
    ),
    "DeleteOperationRequest": (("name", 1, "string"),),
    "DeleteRevisionRequest": (
        ("name", 1, "string"),
        ("validate_only", 2, "bool"),
        ("etag", 3, "string"),
    ),
    "DeleteServiceRequest": (
        ("name", 1, "string"),
        ("validate_only", 2, "bool"),
        ("etag", 3, "string"),
    ),
    "DeleteWorkerPoolRequest": (
        ("name", 1, "string"),
        ("validate_only", 2, "bool"),
        ("etag", 3, "string"),
    ),
    "EmptyDirVolumeSource": (
        ("medium", 1, "enum EmptyDirVolumeSource_Medium"),
        ("size_limit", 2, "string"),
    ),
    "EnvVar": (
        ("name", 1, "string"),
        ("value", 2, "string"),
        ("value_source", 3, "message EnvVarSource"),
    ),
    "EnvVarSource": (("secret_key_ref", 1, "message SecretKeySelector"),),
    "Execution": (
        ("name", 1, "string"),
        ("uid", 2, "string"),
        ("creator", 32, "string"),
        ("generation", 3, "int64"),
        ("labels", 4, "map string string"),
        ("annotations", 5, "map string string"),
        ("create_time", 6, "message google.protobuf.Timestamp"),
        ("start_time", 22, "message google.protobuf.Timestamp"),
        ("completion_time", 7, "message google.protobuf.Timestamp"),
        ("update_time", 8, "message google.protobuf.Timestamp"),
        ("delete_time", 9, "message google.protobuf.Timestamp"),
        ("expire_time", 10, "message google.protobuf.Timestamp"),
        ("launch_stage", 11, "enum LaunchStage"),
        ("job", 12, "string"),
        ("parallelism", 13, "int32"),
        ("task_count", 14, "int32"),
        ("template", 15, "message TaskTemplate"),
        ("reconciling", 16, "bool"),
        ("conditions", 17, "repeated message Condition"),
        ("observed_generation", 18, "int64"),
        ("running_count", 19, "int32"),
        ("succeeded_count", 20, "int32"),
        ("failed_count", 21, "int32"),
        ("cancelled_count", 24, "int32"),
        ("retried_count", 25, "int32"),
        ("log_uri", 26, "string"),
        ("satisfies_pzs", 27, "bool"),
        ("client", 33, "string"),
        ("client_version", 34, "string"),
        ("etag", 99, "string"),
    ),
    "ExecutionReference": (
        ("name", 1, "string"),
        ("create_time", 2, "message google.protobuf.Timestamp"),
        ("completion_time", 3, "message google.protobuf.Timestamp"),
        ("delete_time", 5, "message google.protobuf.Timestamp"),
        ("completion_status", 4, "enum ExecutionReference_CompletionStatus"),
    ),
    "ExecutionTemplate": (
        ("labels", 1, "map string string"),
        ("annotations", 2, "map string string"),
        ("parallelism", 3, "int32"),
        ("task_count", 4, "int32"),
        ("template", 5, "message TaskTemplate"),
        ("delay_execution", 8, "optional bool"),
        ("client", 9, "string"),
        ("client_version", 10, "string"),
    ),
    "Expr": (
        ("expression", 1, "string"),
        ("title", 2, "string"),
        ("description", 3, "string"),
        ("location", 4, "string"),
    ),
    "GCSVolumeSource": (
        ("bucket", 1, "string"),
        ("read_only", 2, "bool"),
        ("mount_options", 3, "repeated string"),
    ),
    "GRPCAction": (
        ("port", 1, "int32"),
        ("service", 2, "string"),
    ),
    "GetExecutionRequest": (("name", 1, "string"),),
    "GetIamPolicyRequest": (
        ("resource", 1, "string"),
        ("options", 2, "message GetPolicyOptions"),
    ),
    "GetJobRequest": (("name", 1, "string"),),
    "GetOperationRequest": (("name", 1, "string"),),
    "GetPolicyOptions": (("requested_policy_version", 1, "int32"),),
    "GetRevisionRequest": (("name", 1, "string"),),
    "GetServiceRequest": (("name", 1, "string"),),
    "GetTaskRequest": (("name", 1, "string"),),
    "GetWorkerPoolRequest": (("name", 1, "string"),),
    "HTTPGetAction": (
        ("path", 1, "string"),
        ("http_headers", 4, "repeated message HTTPHeader"),
        ("port", 5, "int32"),
    ),
    "HTTPHeader": (
        ("name", 1, "string"),
        ("value", 2, "string"),
    ),
    "InstanceSplit": (
        ("type", 1, "enum InstanceSplitAllocationType"),
        ("revision", 2, "string"),
        ("percent", 3, "int32"),
    ),
    "InstanceSplitStatus": (
        ("type", 1, "enum InstanceSplitAllocationType"),
        ("revision", 2, "string"),
        ("percent", 3, "int32"),
    ),
    "Job": (
        ("name", 1, "string"),
        ("uid", 2, "string"),
        ("generation", 3, "int64"),
        ("labels", 4, "map string string"),
        ("annotations", 5, "map string string"),
        ("create_time", 6, "message google.protobuf.Timestamp"),
        ("update_time", 7, "message google.protobuf.Timestamp"),
        ("delete_time", 8, "message google.protobuf.Timestamp"),
        ("expire_time", 9, "message google.protobuf.Timestamp"),
        ("creator", 10, "string"),
        ("last_modifier", 11, "string"),
        ("client", 12, "string"),
        ("client_version", 13, "string"),
        ("launch_stage", 14, "enum LaunchStage"),
        ("binary_authorization", 15, "message BinaryAuthorization"),
        ("template", 16, "message ExecutionTemplate"),
        ("observed_generation", 17, "int64"),
        ("terminal_condition", 18, "message Condition"),
        ("conditions", 19, "repeated message Condition"),
        ("execution_count", 20, "int32"),
        ("latest_created_execution", 22, "message ExecutionReference"),
        ("reconciling", 23, "bool"),
        ("satisfies_pzs", 25, "bool"),
        ("start_execution_token", 26, "string"),
        ("run_execution_token", 27, "string"),
        ("functional_type", 31, "enum FunctionalType"),
        ("etag", 99, "string"),
    ),
    "ListExecutionsRequest": (
        ("parent", 1, "string"),
        ("page_size", 2, "int32"),
        ("page_token", 3, "string"),
        ("show_deleted", 4, "bool"),
    ),
    "ListExecutionsResponse": (
        ("executions", 1, "repeated message Execution"),
        ("next_page_token", 2, "string"),
    ),
    "ListJobsRequest": (
        ("parent", 1, "string"),
        ("page_size", 2, "int32"),
        ("page_token", 3, "string"),
        ("show_deleted", 4, "bool"),
    ),
    "ListJobsResponse": (
        ("jobs", 1, "repeated message Job"),
        ("next_page_token", 2, "string"),
    ),
    "ListOperationsRequest": (
        ("name", 4, "string"),
        ("filter", 1, "string"),
        ("page_size", 2, "int32"),
        ("page_token", 3, "string"),
        ("return_partial_success", 5, "bool"),
    ),
    "ListOperationsResponse": (
        ("operations", 1, "repeated message Operation"),
        ("next_page_token", 2, "string"),
        ("unreachable", 3, "repeated string"),
    ),
    "ListRevisionsRequest": (
        ("parent", 1, "string"),
        ("page_size", 2, "int32"),
        ("page_token", 3, "string"),
        ("show_deleted", 4, "bool"),
    ),
    "ListRevisionsResponse": (
        ("revisions", 1, "repeated message Revision"),
        ("next_page_token", 2, "string"),
    ),
    "ListServicesRequest": (
        ("parent", 1, "string"),
        ("page_size", 2, "int32"),
        ("page_token", 3, "string"),
        ("show_deleted", 4, "bool"),
    ),
    "ListServicesResponse": (
        ("services", 1, "repeated message Service"),
        ("next_page_token", 2, "string"),
        ("unreachable", 3, "repeated string"),
    ),
    "ListTasksRequest": (
        ("parent", 1, "string"),
        ("page_size", 2, "int32"),
        ("page_token", 3, "string"),
        ("show_deleted", 4, "bool"),
    ),
    "ListTasksResponse": (
        ("tasks", 1, "repeated message Task"),
        ("next_page_token", 2, "string"),
    ),
    "ListWorkerPoolsRequest": (
        ("parent", 1, "string"),
        ("page_size", 2, "int32"),
        ("page_token", 3, "string"),
        ("show_deleted", 4, "bool"),
    ),
    "ListWorkerPoolsResponse": (
        ("worker_pools", 1, "repeated message WorkerPool"),
        ("next_page_token", 2, "string"),
    ),
    "NFSVolumeSource": (
        ("server", 1, "string"),
        ("path", 2, "string"),
        ("read_only", 3, "bool"),
    ),
    "NodeSelector": (("accelerator", 1, "string"),),
    "Operation": (
        ("name", 1, "string"),
        ("metadata", 2, "message google.protobuf.Any"),
        ("done", 3, "bool"),
        ("error", 4, "message Status"),
        ("response", 5, "message google.protobuf.Any"),
    ),
    "Policy": (
        ("version", 1, "int32"),
        ("bindings", 4, "repeated message Binding"),
        ("audit_configs", 6, "repeated message AuditConfig"),
        ("etag", 3, "bytes"),
    ),
    "Probe": (
        ("initial_delay_seconds", 1, "int32"),
        ("timeout_seconds", 2, "int32"),
        ("period_seconds", 3, "int32"),
        ("failure_threshold", 4, "int32"),
        ("http_get", 5, "message HTTPGetAction"),
        ("tcp_socket", 6, "message TCPSocketAction"),
        ("grpc", 7, "message GRPCAction"),
    ),
    "ResourceRequirements": (
        ("limits", 1, "map string string"),
        ("cpu_idle", 2, "bool"),
        ("startup_cpu_boost", 3, "bool"),
    ),
    "Revision": (
        ("name", 1, "string"),
        ("uid", 2, "string"),
        ("generation", 3, "int64"),
        ("labels", 4, "map string string"),
        ("annotations", 5, "map string string"),
        ("create_time", 6, "message google.protobuf.Timestamp"),
        ("update_time", 7, "message google.protobuf.Timestamp"),
        ("delete_time", 8, "message google.protobuf.Timestamp"),
        ("expire_time", 9, "message google.protobuf.Timestamp"),
        ("launch_stage", 10, "enum LaunchStage"),
        ("service", 11, "string"),
        ("scaling", 12, "message RevisionScaling"),
        ("vpc_access", 13, "message VpcAccess"),
        ("max_instance_request_concurrency", 34, "int32"),
        ("timeout", 15, "message google.protobuf.Duration"),
        ("service_account", 16, "string"),
        ("containers", 17, "repeated message Container"),
        ("sandboxes", 56, "message SandboxConfiguration"),
        ("volumes", 18, "repeated message Volume"),
        ("execution_environment", 20, "enum ExecutionEnvironment"),
        ("encryption_key", 21, "string"),
        ("service_mesh", 22, "message ServiceMesh"),
        ("encryption_key_revocation_action", 23, "enum EncryptionKeyRevocationAction"),
        ("encryption_key_shutdown_duration", 24, "message google.protobuf.Duration"),
        ("reconciling", 30, "bool"),
        ("conditions", 31, "repeated message Condition"),
        ("observed_generation", 32, "int64"),
        ("log_uri", 33, "string"),
        ("container_statuses", 35, "repeated message ContainerStatus"),
        ("satisfies_pzs", 37, "bool"),
        ("session_affinity", 38, "bool"),
        ("scaling_status", 39, "message RevisionScalingStatus"),
        ("node_selector", 40, "message NodeSelector"),
        ("workload_identity_config", 52, "message WorkloadIdentityConfig"),
        ("gpu_zonal_redundancy_disabled", 48, "optional bool"),
        ("creator", 49, "string"),
        ("client", 53, "string"),
        ("client_version", 54, "string"),
        ("ambient_networking", 59, "message AmbientNetworking"),
        ("etag", 99, "string"),
    ),
    "RevisionScaling": (
        ("min_instance_count", 1, "int32"),
        ("max_instance_count", 2, "int32"),
        ("cpu_utilization", 4, "optional float"),
        ("concurrency_utilization", 5, "optional float"),
    ),
    "RevisionScalingStatus": (("desired_min_instance_count", 1, "int32"),),
    "RevisionTemplate": (
        ("revision", 1, "string"),
        ("labels", 2, "map string string"),
        ("annotations", 3, "map string string"),
        ("scaling", 4, "message RevisionScaling"),
        ("vpc_access", 6, "message VpcAccess"),
        ("timeout", 8, "message google.protobuf.Duration"),
        ("service_account", 9, "string"),
        ("containers", 10, "repeated message Container"),
        ("sandboxes", 31, "message SandboxConfiguration"),
        ("volumes", 11, "repeated message Volume"),
        ("execution_environment", 13, "enum ExecutionEnvironment"),
        ("encryption_key", 14, "string"),
        ("max_instance_request_concurrency", 15, "int32"),
        ("service_mesh", 16, "message ServiceMesh"),
        ("encryption_key_revocation_action", 17, "enum EncryptionKeyRevocationAction"),
        ("encryption_key_shutdown_duration", 18, "message google.protobuf.Duration"),
        ("session_affinity", 19, "bool"),
        ("health_check_disabled", 20, "bool"),
        ("node_selector", 21, "message NodeSelector"),
        ("workload_identity_config", 27, "message WorkloadIdentityConfig"),
        ("gpu_zonal_redundancy_disabled", 24, "optional bool"),
        ("client", 28, "string"),
        ("client_version", 29, "string"),
        ("ambient_networking", 33, "message AmbientNetworking"),
    ),
    "RunJobRequest": (
        ("name", 1, "string"),
        ("validate_only", 2, "bool"),
        ("etag", 3, "string"),
        ("overrides", 4, "message RunJobRequest_Overrides"),
    ),
    "RunJobRequest_Overrides": (
        ("container_overrides", 1, "repeated message RunJobRequest_Overrides_ContainerOverride"),
        ("task_count", 2, "int32"),
        ("timeout", 4, "message google.protobuf.Duration"),
        ("delay_execution", 6, "optional bool"),
    ),
    "RunJobRequest_Overrides_ContainerOverride": (
        ("name", 1, "string"),
        ("args", 2, "repeated string"),
        ("env", 3, "repeated message EnvVar"),
        ("clear_args", 4, "bool"),
    ),
    "SandboxConfiguration": (("templates", 4, "repeated message SandboxTemplate"),),
    "SandboxTemplate": (
        ("name", 1, "string"),
        ("image", 2, "string"),
        ("command", 3, "repeated string"),
        ("args", 4, "repeated string"),
        ("env", 5, "repeated message EnvVar"),
        ("volume_mounts", 7, "repeated message VolumeMount"),
        ("working_dir", 8, "string"),
    ),
    "SecretKeySelector": (
        ("secret", 1, "string"),
        ("version", 2, "string"),
    ),
    "SecretVolumeSource": (
        ("secret", 1, "string"),
        ("items", 2, "repeated message VersionToPath"),
        ("default_mode", 3, "int32"),
    ),
    "Service": (
        ("name", 1, "string"),
        ("description", 2, "string"),
        ("uid", 3, "string"),
        ("generation", 4, "int64"),
        ("labels", 5, "map string string"),
        ("annotations", 6, "map string string"),
        ("create_time", 7, "message google.protobuf.Timestamp"),
        ("update_time", 8, "message google.protobuf.Timestamp"),
        ("delete_time", 9, "message google.protobuf.Timestamp"),
        ("expire_time", 10, "message google.protobuf.Timestamp"),
        ("creator", 11, "string"),
        ("last_modifier", 12, "string"),
        ("client", 13, "string"),
        ("client_version", 14, "string"),
        ("ingress", 15, "enum IngressTraffic"),
        ("launch_stage", 16, "enum LaunchStage"),
        ("binary_authorization", 17, "message BinaryAuthorization"),
        ("template", 18, "message RevisionTemplate"),
        ("traffic", 19, "repeated message TrafficTarget"),
        ("scaling", 20, "message ServiceScaling"),
        ("invoker_iam_disabled", 21, "bool"),
        ("default_uri_disabled", 22, "bool"),
        ("urls", 24, "repeated string"),
        ("iap_enabled", 25, "bool"),
        ("ssh_enabled", 29, "optional bool"),
        ("multi_region_settings", 26, "message Service_MultiRegionSettings"),
        ("custom_audiences", 37, "repeated string"),
        ("observed_generation", 30, "int64"),
        ("terminal_condition", 31, "message Condition"),
        ("conditions", 32, "repeated message Condition"),
        ("latest_ready_revision", 33, "string"),
        ("latest_created_revision", 34, "string"),
        ("traffic_statuses", 35, "repeated message TrafficTargetStatus"),
        ("uri", 36, "string"),
        ("satisfies_pzs", 38, "bool"),
        ("threat_detection_enabled", 40, "bool"),
        ("build_config", 41, "message BuildConfig"),
        ("functional_type", 42, "enum FunctionalType"),
        ("reconciling", 98, "bool"),
        ("etag", 99, "string"),
    ),
    "ServiceMesh": (("mesh", 1, "string"),),
    "ServiceScaling": (
        ("min_instance_count", 1, "int32"),
        ("scaling_mode", 3, "enum ServiceScaling_ScalingMode"),
        ("max_instance_count", 4, "int32"),
        ("manual_instance_count", 6, "optional int32"),
    ),
    "Service_MultiRegionSettings": (
        ("regions", 1, "repeated string"),
        ("multi_region_id", 2, "string"),
    ),
    "SetIamPolicyRequest": (
        ("resource", 1, "string"),
        ("policy", 2, "message Policy"),
        ("update_mask", 3, "message google.protobuf.FieldMask"),
    ),
    "SourceCode": (
        ("cloud_storage_source", 1, "message SourceCode_CloudStorageSource"),
        ("inlined_source", 2, "message SourceCode_InlinedSource"),
    ),
    "SourceCode_CloudStorageSource": (
        ("bucket", 1, "string"),
        ("object", 2, "string"),
        ("generation", 3, "int64"),
    ),
    "SourceCode_InlinedSource": (("sources", 1, "repeated message SourceCode_SourceFile"),),
    "SourceCode_SourceFile": (
        ("filename", 1, "string"),
        ("content", 2, "string"),
    ),
    "Status": (
        ("code", 1, "int32"),
        ("message", 2, "string"),
        ("details", 3, "repeated message google.protobuf.Any"),
    ),
    "TCPSocketAction": (("port", 1, "int32"),),
    "Task": (
        ("name", 1, "string"),
        ("uid", 2, "string"),
        ("generation", 3, "int64"),
        ("labels", 4, "map string string"),
        ("annotations", 5, "map string string"),
        ("create_time", 6, "message google.protobuf.Timestamp"),
        ("scheduled_time", 34, "message google.protobuf.Timestamp"),
        ("start_time", 27, "message google.protobuf.Timestamp"),
        ("completion_time", 7, "message google.protobuf.Timestamp"),
        ("update_time", 8, "message google.protobuf.Timestamp"),
        ("delete_time", 9, "message google.protobuf.Timestamp"),
        ("expire_time", 10, "message google.protobuf.Timestamp"),
        ("job", 12, "string"),
        ("execution", 13, "string"),
        ("containers", 14, "repeated message Container"),
        ("sandboxes", 40, "message SandboxConfiguration"),
        ("volumes", 15, "repeated message Volume"),
        ("max_retries", 16, "int32"),
        ("timeout", 17, "message google.protobuf.Duration"),
        ("service_account", 18, "string"),
        ("execution_environment", 20, "enum ExecutionEnvironment"),
        ("reconciling", 21, "bool"),
        ("conditions", 22, "repeated message Condition"),
        ("observed_generation", 23, "int64"),
        ("index", 24, "int32"),
        ("retried", 25, "int32"),
        ("last_attempt_result", 26, "message TaskAttemptResult"),
        ("encryption_key", 28, "string"),
        ("vpc_access", 29, "message VpcAccess"),
        ("log_uri", 32, "string"),
        ("satisfies_pzs", 33, "bool"),
        ("node_selector", 36, "message NodeSelector"),
        ("gpu_zonal_redundancy_disabled", 37, "optional bool"),
        ("workload_identity_config", 38, "message WorkloadIdentityConfig"),
        ("etag", 99, "string"),
    ),
    "TaskAttemptResult": (
        ("status", 1, "message Status"),
        ("exit_code", 2, "int32"),
        ("term_signal", 3, "int32"),
    ),
    "TaskTemplate": (
        ("containers", 1, "repeated message Container"),
        ("sandboxes", 15, "message SandboxConfiguration"),
        ("volumes", 2, "repeated message Volume"),
        ("max_retries", 3, "int32"),
        ("timeout", 4, "message google.protobuf.Duration"),
        ("service_account", 5, "string"),
        ("execution_environment", 6, "enum ExecutionEnvironment"),
        ("encryption_key", 7, "string"),
        ("vpc_access", 8, "message VpcAccess"),
        ("node_selector", 11, "message NodeSelector"),
        ("gpu_zonal_redundancy_disabled", 12, "optional bool"),
        ("workload_identity_config", 13, "message WorkloadIdentityConfig"),
    ),
    "TestIamPermissionsRequest": (
        ("resource", 1, "string"),
        ("permissions", 2, "repeated string"),
    ),
    "TestIamPermissionsResponse": (("permissions", 1, "repeated string"),),
    "TrafficTarget": (
        ("type", 1, "enum TrafficTargetAllocationType"),
        ("revision", 2, "string"),
        ("percent", 3, "int32"),
        ("tag", 4, "string"),
    ),
    "TrafficTargetStatus": (
        ("type", 1, "enum TrafficTargetAllocationType"),
        ("revision", 2, "string"),
        ("percent", 3, "int32"),
        ("tag", 4, "string"),
        ("uri", 5, "string"),
    ),
    "UpdateJobRequest": (
        ("job", 1, "message Job"),
        ("validate_only", 3, "bool"),
        ("allow_missing", 4, "bool"),
    ),
    "UpdateServiceRequest": (
        ("update_mask", 2, "message google.protobuf.FieldMask"),
        ("service", 1, "message Service"),
        ("validate_only", 3, "bool"),
        ("allow_missing", 4, "bool"),
        ("force_new_revision", 5, "bool"),
    ),
    "UpdateWorkerPoolRequest": (
        ("update_mask", 2, "message google.protobuf.FieldMask"),
        ("worker_pool", 1, "message WorkerPool"),
        ("validate_only", 3, "bool"),
        ("allow_missing", 4, "bool"),
        ("force_new_revision", 5, "bool"),
    ),
    "VersionToPath": (
        ("path", 1, "string"),
        ("version", 2, "string"),
        ("mode", 3, "int32"),
    ),
    "Volume": (
        ("name", 1, "string"),
        ("secret", 2, "message SecretVolumeSource"),
        ("cloud_sql_instance", 3, "message CloudSqlInstance"),
        ("empty_dir", 4, "message EmptyDirVolumeSource"),
        ("nfs", 5, "message NFSVolumeSource"),
        ("gcs", 6, "message GCSVolumeSource"),
    ),
    "VolumeMount": (
        ("name", 1, "string"),
        ("mount_path", 3, "string"),
        ("sub_path", 4, "string"),
    ),
    "VpcAccess": (
        ("connector", 1, "string"),
        ("egress", 2, "enum VpcAccess_VpcEgress"),
        ("network_interfaces", 3, "repeated message VpcAccess_NetworkInterface"),
    ),
    "VpcAccess_NetworkInterface": (
        ("network", 1, "string"),
        ("subnetwork", 2, "string"),
        ("tags", 3, "repeated string"),
    ),
    "WaitOperationRequest": (
        ("name", 1, "string"),
        ("timeout", 2, "message google.protobuf.Duration"),
    ),
    "WorkerPool": (
        ("name", 1, "string"),
        ("description", 2, "string"),
        ("uid", 3, "string"),
        ("generation", 4, "int64"),
        ("labels", 5, "map string string"),
        ("annotations", 6, "map string string"),
        ("create_time", 7, "message google.protobuf.Timestamp"),
        ("update_time", 8, "message google.protobuf.Timestamp"),
        ("delete_time", 9, "message google.protobuf.Timestamp"),
        ("expire_time", 10, "message google.protobuf.Timestamp"),
        ("creator", 11, "string"),
        ("last_modifier", 12, "string"),
        ("client", 13, "string"),
        ("client_version", 14, "string"),
        ("launch_stage", 16, "enum LaunchStage"),
        ("binary_authorization", 17, "message BinaryAuthorization"),
        ("template", 18, "message WorkerPoolRevisionTemplate"),
        ("instance_splits", 26, "repeated message InstanceSplit"),
        ("scaling", 20, "message WorkerPoolScaling"),
        ("observed_generation", 30, "int64"),
        ("terminal_condition", 31, "message Condition"),
        ("conditions", 32, "repeated message Condition"),
        ("latest_ready_revision", 33, "string"),
        ("latest_created_revision", 34, "string"),
        ("instance_split_statuses", 27, "repeated message InstanceSplitStatus"),
        ("threat_detection_enabled", 28, "bool"),
        ("custom_audiences", 37, "repeated string"),
        ("satisfies_pzs", 38, "bool"),
        ("reconciling", 98, "bool"),
        ("etag", 99, "string"),
    ),
    "WorkerPoolRevisionTemplate": (
        ("revision", 1, "string"),
        ("labels", 2, "map string string"),
        ("annotations", 3, "map string string"),
        ("vpc_access", 4, "message VpcAccess"),
        ("service_account", 5, "string"),
        ("containers", 6, "repeated message Container"),
        ("sandboxes", 19, "message SandboxConfiguration"),
        ("volumes", 7, "repeated message Volume"),
        ("encryption_key", 8, "string"),
        ("service_mesh", 9, "message ServiceMesh"),
        ("encryption_key_revocation_action", 10, "enum EncryptionKeyRevocationAction"),
        ("encryption_key_shutdown_duration", 11, "message google.protobuf.Duration"),
        ("node_selector", 13, "message NodeSelector"),
        ("gpu_zonal_redundancy_disabled", 16, "optional bool"),
        ("client", 17, "string"),
        ("client_version", 18, "string"),
    ),
    "WorkerPoolScaling": (
        ("min_instance_count", 1, "optional int32"),
        ("max_instance_count", 2, "optional int32"),
        ("scaling_mode", 5, "enum WorkerPoolScaling_ScalingMode"),
        ("manual_instance_count", 6, "optional int32"),
        ("cpu_scaling", 8, "optional message CpuScaling"),
    ),
    "WorkloadIdentityConfig": (
        ("identity", 1, "string"),
        ("identity_type", 2, "enum IdentityType"),
        ("identity_certificate_enabled", 3, "optional bool"),
    ),
}

# name -> ((value name, number), ...)
ENUMS: Final[dict[str, tuple[tuple[str, int], ...]]] = {
    "AmbientScope": (
        ("AMBIENT_SCOPE_UNSPECIFIED", 0),
        ("AMBIENT_SCOPE_REGIONAL", 1),
        ("AMBIENT_SCOPE_GLOBAL", 2),
    ),
    "AuditLogConfig_LogType": (
        ("LOG_TYPE_UNSPECIFIED", 0),
        ("ADMIN_READ", 1),
        ("DATA_WRITE", 2),
        ("DATA_READ", 3),
    ),
    "Condition_CommonReason": (
        ("COMMON_REASON_UNDEFINED", 0),
        ("UNKNOWN", 1),
        ("REVISION_FAILED", 3),
        ("PROGRESS_DEADLINE_EXCEEDED", 4),
        ("CONTAINER_MISSING", 6),
        ("CONTAINER_PERMISSION_DENIED", 7),
        ("CONTAINER_IMAGE_UNAUTHORIZED", 8),
        ("CONTAINER_IMAGE_AUTHORIZATION_CHECK_FAILED", 9),
        ("ENCRYPTION_KEY_PERMISSION_DENIED", 10),
        ("ENCRYPTION_KEY_CHECK_FAILED", 11),
        ("SECRETS_ACCESS_CHECK_FAILED", 12),
        ("WAITING_FOR_OPERATION", 13),
        ("IMMEDIATE_RETRY", 14),
        ("POSTPONED_RETRY", 15),
        ("INTERNAL", 16),
        ("VPC_NETWORK_NOT_FOUND", 17),
    ),
    "Condition_ExecutionReason": (
        ("EXECUTION_REASON_UNDEFINED", 0),
        ("JOB_STATUS_SERVICE_POLLING_ERROR", 1),
        ("NON_ZERO_EXIT_CODE", 2),
        ("CANCELLED", 3),
        ("CANCELLING", 4),
        ("DELETED", 5),
        ("DELAYED_START_PENDING", 6),
        ("DELAYED_EXECUTION_EXCEEDING_DURATION_LIMIT", 7),
    ),
    "Condition_InstanceReason": (
        ("INSTANCE_REASON_UNSPECIFIED", 0),
        ("INSTANCE_DELETED", 1),
        ("INSTANCE_STOPPED", 2),
        ("INSTANCE_STOPPING", 3),
        ("INSTANCE_NON_ZERO_EXIT_CODE", 4),
    ),
    "Condition_RevisionReason": (
        ("REVISION_REASON_UNDEFINED", 0),
        ("PENDING", 1),
        ("RESERVE", 2),
        ("RETIRED", 3),
        ("RETIRING", 4),
        ("RECREATING", 5),
        ("HEALTH_CHECK_CONTAINER_ERROR", 6),
        ("CUSTOMIZED_PATH_RESPONSE_PENDING", 7),
        ("MIN_INSTANCES_NOT_PROVISIONED", 8),
        ("ACTIVE_REVISION_LIMIT_REACHED", 9),
        ("NO_DEPLOYMENT", 10),
        ("HEALTH_CHECK_SKIPPED", 11),
        ("MIN_INSTANCES_WARMING", 12),
    ),
    "Condition_Severity": (
        ("SEVERITY_UNSPECIFIED", 0),
        ("ERROR", 1),
        ("WARNING", 2),
        ("INFO", 3),
    ),
    "Condition_State": (
        ("STATE_UNSPECIFIED", 0),
        ("CONDITION_PENDING", 1),
        ("CONDITION_RECONCILING", 2),
        ("CONDITION_FAILED", 3),
        ("CONDITION_SUCCEEDED", 4),
    ),
    "EmptyDirVolumeSource_Medium": (
        ("MEDIUM_UNSPECIFIED", 0),
        ("MEMORY", 1),
        ("DISK", 2),
    ),
    "EncryptionKeyRevocationAction": (
        ("ENCRYPTION_KEY_REVOCATION_ACTION_UNSPECIFIED", 0),
        ("PREVENT_NEW", 1),
        ("SHUTDOWN", 2),
    ),
    "ExecutionEnvironment": (
        ("EXECUTION_ENVIRONMENT_UNSPECIFIED", 0),
        ("EXECUTION_ENVIRONMENT_GEN1", 1),
        ("EXECUTION_ENVIRONMENT_GEN2", 2),
    ),
    "ExecutionReference_CompletionStatus": (
        ("COMPLETION_STATUS_UNSPECIFIED", 0),
        ("EXECUTION_SUCCEEDED", 1),
        ("EXECUTION_FAILED", 2),
        ("EXECUTION_RUNNING", 3),
        ("EXECUTION_PENDING", 4),
        ("EXECUTION_CANCELLED", 5),
    ),
    "FunctionalType": (
        ("FUNCTIONAL_TYPE_UNSPECIFIED", 0),
        ("FUNCTIONAL_TYPE_AGENT", 1),
        ("FUNCTIONAL_TYPE_MCP_SERVER", 2),
    ),
    "IdentityType": (
        ("IDENTITY_TYPE_UNSPECIFIED", 0),
        ("IDENTITY_TYPE_SERVICE_ACCOUNT", 1),
        ("IDENTITY_TYPE_AGENT_IDENTITY", 3),
    ),
    "IngressTraffic": (
        ("INGRESS_TRAFFIC_UNSPECIFIED", 0),
        ("INGRESS_TRAFFIC_ALL", 1),
        ("INGRESS_TRAFFIC_INTERNAL_ONLY", 2),
        ("INGRESS_TRAFFIC_INTERNAL_LOAD_BALANCER", 3),
        ("INGRESS_TRAFFIC_NONE", 4),
    ),
    "InstanceSplitAllocationType": (
        ("INSTANCE_SPLIT_ALLOCATION_TYPE_UNSPECIFIED", 0),
        ("INSTANCE_SPLIT_ALLOCATION_TYPE_LATEST", 1),
        ("INSTANCE_SPLIT_ALLOCATION_TYPE_REVISION", 2),
    ),
    "LaunchStage": (
        ("LAUNCH_STAGE_UNSPECIFIED", 0),
        ("UNIMPLEMENTED", 6),
        ("PRELAUNCH", 7),
        ("EARLY_ACCESS", 1),
        ("ALPHA", 2),
        ("BETA", 3),
        ("GA", 4),
        ("DEPRECATED", 5),
    ),
    "ServiceScaling_ScalingMode": (
        ("SCALING_MODE_UNSPECIFIED", 0),
        ("AUTOMATIC", 1),
        ("MANUAL", 2),
    ),
    "TrafficTargetAllocationType": (
        ("TRAFFIC_TARGET_ALLOCATION_TYPE_UNSPECIFIED", 0),
        ("TRAFFIC_TARGET_ALLOCATION_TYPE_LATEST", 1),
        ("TRAFFIC_TARGET_ALLOCATION_TYPE_REVISION", 2),
    ),
    "VpcAccess_VpcEgress": (
        ("VPC_EGRESS_UNSPECIFIED", 0),
        ("ALL_TRAFFIC", 1),
        ("PRIVATE_RANGES_ONLY", 2),
    ),
    "WorkerPoolScaling_ScalingMode": (
        ("SCALING_MODE_UNSPECIFIED", 0),
        ("AUTOMATIC", 1),
        ("MANUAL", 2),
    ),
}


@dataclass(frozen=True)
class Route:
    """The REST call one method means. `name` is the pattern the resource name must match after
    the location; `key` is the request field that holds that name. `tail` is added to the path,
    `sub` is the request field that is the body, and `query` are the request fields that the REST
    route reads as query values."""

    verb: str
    name: str = ""
    key: str = "name"
    tail: str = ""
    sub: str | None = None
    query: tuple[str, ...] = ()
    body: bool = False


_ID = "[^/]+"
_SERVICE = f"/services/{_ID}"
_JOB = f"/jobs/{_ID}"
_POOL = f"/workerPools/{_ID}"
_EXECUTION = f"{_JOB}/executions/{_ID}"
_PARENT = f"({_SERVICE}|{_POOL})"
_LIST = ("pageSize", "pageToken", "showDeleted")
_CHANGE = ("updateMask", "validateOnly", "allowMissing", "forceNewRevision")
_REMOVE = ("validateOnly", "etag")


def _crud(service: str, kind: str, collection: str, pattern: str) -> dict[tuple[str, str], Route]:
    """The routes of Create, Get, List, Update, Delete and the IAM methods of one resource kind."""
    sub = kind[0].lower() + kind[1:]
    return {
        (service, f"Create{kind}"): Route(
            "POST",
            key="parent",
            tail=f"/{collection}",
            sub=sub,
            query=(f"{sub}Id", "validateOnly"),
        ),
        (service, f"Get{kind}"): Route("GET", pattern),
        (service, f"List{kind}s"): Route("GET", key="parent", tail=f"/{collection}", query=_LIST),
        (service, f"Update{kind}"): Route("PATCH", pattern, sub=sub, query=_CHANGE),
        (service, f"Delete{kind}"): Route("DELETE", pattern, query=_REMOVE),
        (service, "GetIamPolicy"): Route("GET", pattern, key="resource", tail=":getIamPolicy"),
        (service, "SetIamPolicy"): Route(
            "POST", pattern, key="resource", tail=":setIamPolicy", body=True
        ),
        (service, "TestIamPermissions"): Route(
            "POST", pattern, key="resource", tail=":testIamPermissions", body=True
        ),
    }


ROUTES: Final[dict[tuple[str, str], Route]] = {
    **_crud("Services", "Service", "services", _SERVICE),
    **_crud("Jobs", "Job", "jobs", _JOB),
    **_crud("WorkerPools", "WorkerPool", "workerPools", _POOL),
    ("Jobs", "RunJob"): Route("POST", _JOB, tail=":run", body=True),
    ("Revisions", "GetRevision"): Route("GET", f"{_PARENT}/revisions/{_ID}"),
    ("Revisions", "ListRevisions"): Route(
        "GET", _PARENT, key="parent", tail="/revisions", query=_LIST
    ),
    ("Revisions", "DeleteRevision"): Route("DELETE", f"{_PARENT}/revisions/{_ID}", query=_REMOVE),
    ("Executions", "GetExecution"): Route("GET", _EXECUTION),
    ("Executions", "ListExecutions"): Route(
        "GET", _JOB, key="parent", tail="/executions", query=_LIST
    ),
    ("Executions", "DeleteExecution"): Route("DELETE", _EXECUTION, query=_REMOVE),
    ("Executions", "CancelExecution"): Route("POST", _EXECUTION, tail=":cancel", body=True),
    ("Tasks", "GetTask"): Route("GET", f"{_EXECUTION}/tasks/{_ID}"),
    ("Tasks", "ListTasks"): Route("GET", _EXECUTION, key="parent", tail="/tasks", query=_LIST),
}


def _text(value: object) -> str:
    return str(value).lower() if isinstance(value, bool) else str(value)


def form(path: str, body: Mapping[str, Any]) -> tuple[str, str, str, dict[str, Any]]:
    """The REST method, path, query string and body of one gRPC call with this JSON request."""
    service, method = path.strip("/").split("/")
    route = ROUTES[service.rsplit(".", 1)[1], method]
    # The request of an update has no name of its own: it is inside the message that changes.
    changed = route.verb == "PATCH"
    source = body.get(route.sub or "", {}) if changed else body
    name = str(source.get("name" if changed else route.key, ""))
    if re.fullmatch(f"projects/{_ID}/locations/{_ID}{route.name}", name) is None:
        raise Refused("NOT_FOUND", google_containers.UNKNOWN, 404)
    query = urlencode({key: _text(body[key]) for key in route.query if key in body})
    payload: dict[str, Any] = {}
    if route.sub:
        payload = dict(body.get(route.sub, {}))
    elif route.body:
        payload = {key: item for key, item in body.items() if key != route.key}
    return route.verb, f"/v2/{quote(name, safe='/')}{route.tail}", query, payload


@cache
def _classes() -> dict[str, type[Message]]:
    """The message classes of the tables, built once, at first use."""
    return messages.build(RUN, "google/cloud/run/v2/serve_table.proto", MESSAGES, ENUMS)


def _cls(name: str) -> type[Message]:
    return _classes()["Operation" if name == LRO else name]


def packed_of(reply: Mapping[str, Any]) -> dict[str, type[Message]]:
    """For each Any field of a reply that has an "@type" of a class of these tables, that class."""
    by_name = {cls.DESCRIPTOR.full_name: cls for cls in _classes().values()}
    packed: dict[str, type[Message]] = {}
    for field in ("metadata", "response"):
        value = reply.get(field)
        if isinstance(value, Mapping):
            cls = by_name.get(str(value.get("@type", "")).rsplit("/", 1)[-1])
            if cls is not None:
                packed[field] = cls
    return packed


def _typed(method: str, reply: Mapping[str, Any]) -> Mapping[str, Any]:
    """An operation with the "@type" of the resource that its method changes on its metadata and
    response, as the .proto's operation_info says. The door puts none on the response, and for
    DeleteRevision names the revision's parent on the metadata."""
    if "metadata" not in reply:
        return reply
    url = TYPE_URL + re.sub("^(Create|Update|Delete)", "", method)
    typed = {f: {**reply[f], "@type": url} for f in ("metadata", "response") if f in reply}
    return {**reply, **typed}


Handle = Callable[[Message, grpc.aio.ServicerContext], Awaitable[Message]]


def _unary(method: calls.Method, invoke: calls.Invoke) -> Handle:
    async def call(request: Message, context: grpc.aio.ServicerContext) -> Message:
        metadata = {
            key.lower(): value
            for key, value in (context.invocation_metadata() or ())
            if isinstance(value, str)
        }
        try:
            reply = await invoke(method.path, metadata, json_format.MessageToDict(request))
        except Refused as refused:
            await context.abort(calls.status_of(refused), refused.message)  # abort never returns
        reply = _typed(method.path.rsplit("/", 1)[1], reply)
        return rest.message_of(reply, method.response, packed_of(reply))

    return call


def grpc_handlers(
    sessions: async_sessionmaker[AsyncSession], settings: Settings
) -> list[grpc.GenericRpcHandler]:
    """The gRPC services of Cloud Run v2, for the server to add; not the operations service."""
    invoke = rest.invoke(
        sessions,
        settings,
        form,
        google_containers.answer,
        store=google_containers.STORE,
        internal=google_containers.INTERNAL,
    )
    handlers: list[grpc.GenericRpcHandler] = []
    for service, (_, rows) in SERVICES.items():
        if service == "google.longrunning.Operations":
            continue
        methods = [
            calls.Method(f"/{service}/{name}", _cls(request), _cls(response))
            for name, request, response in rows
        ]
        handlers.append(
            grpc.method_handlers_generic_handler(
                service,
                {
                    method.path.rsplit("/", 1)[1]: grpc.unary_unary_rpc_method_handler(
                        _unary(method, invoke),
                        request_deserializer=method.request.FromString,
                        response_serializer=method.response.SerializeToString,
                    )
                    for method in methods
                },
            )
        )
    return handlers
