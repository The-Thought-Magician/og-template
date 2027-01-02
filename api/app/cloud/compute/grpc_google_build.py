"""The gRPC service of Cloud Build v1, for the build and trigger calls that the REST door answers.

Each call is turned into the REST call it means (`form`) and answered by the same code as the JSON
door (google_functions.answer), so the key checks, the switches, the answers and the refusals are
the door's own. A refusal ends the call with the status of its HTTP code, as calls.py maps it. A
request with no resource name, or a name that is not of the shape its method takes, is NOT_FOUND,
as an unknown path is for the door. ApproveBuild and ReceiveTriggerWebhook are mapped to their REST
calls too, and get the door's refusal. The methods with no REST route (worker pools, repository
hosts, the other webhooks and the default service account) are not in the table.

A request names its resource by `name` or `parent`, or by `project_id` and an ID, as the .proto's
two HTTP bindings do. RunBuildTrigger's body is its `source`, as in the global binding.

google.longrunning.Operations is not served here: app/cloud/grpc/operations.py answers it.

The tables are written from google/devtools/cloudbuild/v1/cloudbuild.proto of googleapis at its
master branch, read on 2027-01-02. A nested message or enum is named Outer_Inner. HttpBody and
Status are the google.api and google.rpc messages, built in this package: the wire form is the same.
"""

import re
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from functools import cache
from typing import Any, Final
from urllib.parse import quote, urlencode

import grpc
from google.protobuf import empty_pb2, json_format
from google.protobuf.message import Message
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.cloud.call import Refused
from app.cloud.compute import google_functions
from app.cloud.grpc import calls, messages, rest
from app.config import Settings

PACKAGE = "google.devtools.cloudbuild.v1"
PROTO = (
    "https://github.com/googleapis/googleapis/blob/master/"
    "google/devtools/cloudbuild/v1/cloudbuild.proto"
)
LRO = "google.longrunning.Operation"
EMPTY = "google.protobuf.Empty"
UNKNOWN = "This Cloud Functions or Cloud Build call is not known."

# service name -> (address of its .proto, ((method, request, response), ...))
SERVICES: Final[dict[str, tuple[str, tuple[tuple[str, str, str], ...]]]] = {
    "google.devtools.cloudbuild.v1.CloudBuild": (
        PROTO,
        (
            ("CreateBuild", "CreateBuildRequest", LRO),
            ("GetBuild", "GetBuildRequest", "Build"),
            ("ListBuilds", "ListBuildsRequest", "ListBuildsResponse"),
            ("CancelBuild", "CancelBuildRequest", "Build"),
            ("RetryBuild", "RetryBuildRequest", LRO),
            ("ApproveBuild", "ApproveBuildRequest", LRO),
            ("CreateBuildTrigger", "CreateBuildTriggerRequest", "BuildTrigger"),
            ("GetBuildTrigger", "GetBuildTriggerRequest", "BuildTrigger"),
            ("ListBuildTriggers", "ListBuildTriggersRequest", "ListBuildTriggersResponse"),
            ("DeleteBuildTrigger", "DeleteBuildTriggerRequest", EMPTY),
            ("UpdateBuildTrigger", "UpdateBuildTriggerRequest", "BuildTrigger"),
            ("RunBuildTrigger", "RunBuildTriggerRequest", LRO),
            (
                "ReceiveTriggerWebhook",
                "ReceiveTriggerWebhookRequest",
                "ReceiveTriggerWebhookResponse",
            ),
        ),
    ),
}

# name -> ((field name, number, type), ...), as app/cloud/grpc/messages.py reads them
MESSAGES: Final[dict[str, tuple[tuple[str, int, str], ...]]] = {
    "ApprovalConfig": (("approval_required", 1, "bool"),),
    "ApprovalResult": (
        ("approver_account", 2, "string"),
        ("approval_time", 3, "message google.protobuf.Timestamp"),
        ("decision", 4, "enum ApprovalResult_Decision"),
        ("comment", 5, "string"),
        ("url", 6, "string"),
    ),
    "ApproveBuildRequest": (
        ("name", 1, "string"),
        ("approval_result", 2, "message ApprovalResult"),
    ),
    "Artifacts": (
        ("images", 1, "repeated string"),
        ("objects", 2, "message Artifacts_ArtifactObjects"),
        ("maven_artifacts", 3, "repeated message Artifacts_MavenArtifact"),
        ("go_modules", 4, "repeated message Artifacts_GoModule"),
        ("python_packages", 5, "repeated message Artifacts_PythonPackage"),
        ("npm_packages", 6, "repeated message Artifacts_NpmPackage"),
        ("oci", 8, "repeated message Artifacts_Oci"),
        ("generic_artifacts", 9, "repeated message Artifacts_GenericArtifact"),
    ),
    "Artifacts_ArtifactObjects": (
        ("location", 1, "string"),
        ("paths", 2, "repeated string"),
        ("timing", 3, "message TimeSpan"),
    ),
    "Artifacts_GenericArtifact": (
        ("registry_path", 1, "string"),
        ("folder", 2, "string"),
    ),
    "Artifacts_GoModule": (
        ("repository_name", 1, "string"),
        ("repository_location", 2, "string"),
        ("repository_project_id", 3, "string"),
        ("source_path", 4, "string"),
        ("module_path", 5, "string"),
        ("module_version", 6, "string"),
    ),
    "Artifacts_MavenArtifact": (
        ("repository", 1, "string"),
        ("path", 2, "string"),
        ("artifact_id", 3, "string"),
        ("group_id", 4, "string"),
        ("version", 5, "string"),
        ("deploy_folder", 7, "string"),
    ),
    "Artifacts_NpmPackage": (
        ("repository", 1, "string"),
        ("package_path", 2, "string"),
    ),
    "Artifacts_Oci": (
        ("file", 1, "string"),
        ("registry_path", 2, "string"),
        ("tags", 3, "repeated string"),
    ),
    "Artifacts_PythonPackage": (
        ("repository", 1, "string"),
        ("paths", 2, "repeated string"),
    ),
    "BitbucketServerConfig": (
        ("name", 1, "string"),
        ("host_uri", 2, "string"),
        ("secrets", 3, "message BitbucketServerSecrets"),
        ("create_time", 4, "message google.protobuf.Timestamp"),
        ("username", 5, "string"),
        ("webhook_key", 6, "string"),
        ("api_key", 7, "string"),
        ("connected_repositories", 8, "repeated message BitbucketServerRepositoryId"),
        ("peered_network", 9, "string"),
        ("ssl_ca", 12, "string"),
        ("peered_network_ip_range", 13, "string"),
    ),
    "BitbucketServerRepositoryId": (
        ("project_key", 1, "string"),
        ("repo_slug", 2, "string"),
        ("webhook_id", 3, "int32"),
    ),
    "BitbucketServerSecrets": (
        ("admin_access_token_version_name", 1, "string"),
        ("read_access_token_version_name", 2, "string"),
        ("webhook_secret_version_name", 3, "string"),
    ),
    "BitbucketServerTriggerConfig": (
        ("repo_slug", 1, "string"),
        ("project_key", 2, "string"),
        ("pull_request", 3, "message PullRequestFilter"),
        ("push", 4, "message PushFilter"),
        ("bitbucket_server_config_resource", 5, "string"),
        ("bitbucket_server_config", 6, "message BitbucketServerConfig"),
    ),
    "Build": (
        ("name", 45, "string"),
        ("id", 1, "string"),
        ("project_id", 16, "string"),
        ("status", 2, "enum Build_Status"),
        ("status_detail", 24, "string"),
        ("source", 3, "message Source"),
        ("steps", 11, "repeated message BuildStep"),
        ("results", 10, "message Results"),
        ("create_time", 6, "message google.protobuf.Timestamp"),
        ("start_time", 7, "message google.protobuf.Timestamp"),
        ("finish_time", 8, "message google.protobuf.Timestamp"),
        ("timeout", 12, "message google.protobuf.Duration"),
        ("images", 13, "repeated string"),
        ("queue_ttl", 40, "message google.protobuf.Duration"),
        ("artifacts", 37, "message Artifacts"),
        ("logs_bucket", 19, "string"),
        ("source_provenance", 21, "message SourceProvenance"),
        ("build_trigger_id", 22, "string"),
        ("options", 23, "message BuildOptions"),
        ("log_url", 25, "string"),
        ("substitutions", 29, "map string string"),
        ("tags", 31, "repeated string"),
        ("secrets", 32, "repeated message Secret"),
        ("timing", 33, "map string message TimeSpan"),
        ("approval", 44, "message BuildApproval"),
        ("service_account", 42, "string"),
        ("available_secrets", 47, "message Secrets"),
        ("warnings", 49, "repeated message Build_Warning"),
        ("git_config", 48, "message GitConfig"),
        ("failure_info", 51, "message Build_FailureInfo"),
        ("dependencies", 56, "repeated message Dependency"),
    ),
    "BuildApproval": (
        ("state", 1, "enum BuildApproval_State"),
        ("config", 2, "message ApprovalConfig"),
        ("result", 3, "message ApprovalResult"),
    ),
    "BuildOperationMetadata": (("build", 1, "message Build"),),
    "BuildOptions": (
        ("source_provenance_hash", 1, "repeated enum Hash_HashType"),
        ("requested_verify_option", 2, "enum BuildOptions_VerifyOption"),
        ("machine_type", 3, "enum BuildOptions_MachineType"),
        ("disk_size_gb", 6, "int64"),
        ("substitution_option", 4, "enum BuildOptions_SubstitutionOption"),
        ("dynamic_substitutions", 17, "bool"),
        ("automap_substitutions", 22, "bool"),
        ("log_streaming_option", 5, "enum BuildOptions_LogStreamingOption"),
        ("worker_pool", 7, "string"),
        ("pool", 19, "message BuildOptions_PoolOption"),
        ("logging", 11, "enum BuildOptions_LoggingMode"),
        ("env", 12, "repeated string"),
        ("secret_env", 13, "repeated string"),
        ("volumes", 14, "repeated message Volume"),
        ("default_logs_bucket_behavior", 21, "enum BuildOptions_DefaultLogsBucketBehavior"),
        ("enable_structured_logging", 23, "bool"),
        ("pubsub_topic", 24, "string"),
        ("worker_release", 25, "string"),
        ("resolved_worker_release", 26, "string"),
        ("ranked_machine_series", 30, "repeated enum MachineSeries"),
    ),
    "BuildOptions_PoolOption": (
        ("name", 1, "string"),
        ("worker_release", 4, "string"),
        ("resolved_worker_release", 5, "string"),
    ),
    "BuildResourceUsage": (
        ("total_cpu_duration", 1, "message google.protobuf.Duration"),
        ("average_cpu_utilization", 2, "float"),
        ("peak_cpu_utilization", 3, "float"),
        ("average_memory_utilization", 4, "float"),
        ("peak_memory_utilization", 5, "float"),
    ),
    "BuildStep": (
        ("name", 1, "string"),
        ("env", 2, "repeated string"),
        ("args", 3, "repeated string"),
        ("dir", 4, "string"),
        ("id", 5, "string"),
        ("wait_for", 6, "repeated string"),
        ("entrypoint", 7, "string"),
        ("secret_env", 8, "repeated string"),
        ("volumes", 9, "repeated message Volume"),
        ("timing", 10, "message TimeSpan"),
        ("pull_timing", 13, "message TimeSpan"),
        ("timeout", 11, "message google.protobuf.Duration"),
        ("status", 12, "enum Build_Status"),
        ("allow_failure", 14, "bool"),
        ("exit_code", 16, "int32"),
        ("allow_exit_codes", 18, "repeated int32"),
        ("script", 19, "string"),
        ("automap_substitutions", 20, "optional bool"),
        ("results", 21, "repeated message StepResult"),
    ),
    "BuildStepResults": (("results", 1, "map string string"),),
    "BuildTrigger": (
        ("resource_name", 34, "string"),
        ("id", 1, "string"),
        ("description", 10, "string"),
        ("name", 21, "string"),
        ("tags", 19, "repeated string"),
        ("trigger_template", 7, "message RepoSource"),
        ("github", 13, "message GitHubEventsConfig"),
        ("pubsub_config", 29, "message PubsubConfig"),
        ("webhook_config", 31, "message WebhookConfig"),
        ("bitbucket_server_trigger_config", 32, "message BitbucketServerTriggerConfig"),
        ("autodetect", 18, "bool"),
        ("build", 4, "message Build"),
        ("filename", 8, "string"),
        ("git_file_source", 24, "message GitFileSource"),
        ("create_time", 5, "message google.protobuf.Timestamp"),
        ("disabled", 9, "bool"),
        ("substitutions", 11, "map string string"),
        ("ignored_files", 15, "repeated string"),
        ("included_files", 16, "repeated string"),
        ("source_to_build", 26, "message GitRepoSource"),
        ("approval_config", 28, "message ApprovalConfig"),
        ("filter", 30, "string"),
        ("service_account", 33, "string"),
        ("event_type", 37, "enum EventType"),
        ("include_build_logs", 38, "enum BuildTrigger_IncludeBuildLogs"),
        ("repository_event_config", 39, "message RepositoryEventConfig"),
        ("developer_connect_event_config", 40, "message DeveloperConnectEventConfig"),
    ),
    "Build_FailureInfo": (
        ("type", 1, "enum Build_FailureInfo_FailureType"),
        ("detail", 2, "string"),
    ),
    "Build_Warning": (
        ("text", 1, "string"),
        ("priority", 2, "enum Build_Warning_Priority"),
    ),
    "BuiltImage": (
        ("name", 1, "string"),
        ("digest", 3, "string"),
        ("push_timing", 4, "message TimeSpan"),
        ("artifact_registry_package", 5, "string"),
        ("oci_media_type", 6, "enum BuiltImage_OCIMediaType"),
    ),
    "CancelBuildRequest": (
        ("name", 4, "string"),
        ("project_id", 1, "string"),
        ("id", 2, "string"),
    ),
    "ConnectedRepository": (
        ("repository", 1, "string"),
        ("dir", 2, "string"),
        ("revision", 3, "string"),
    ),
    "CreateBuildRequest": (
        ("parent", 4, "string"),
        ("project_id", 1, "string"),
        ("build", 2, "message Build"),
    ),
    "CreateBuildTriggerRequest": (
        ("parent", 3, "string"),
        ("project_id", 1, "string"),
        ("trigger", 2, "message BuildTrigger"),
    ),
    "DeleteBuildTriggerRequest": (
        ("name", 3, "string"),
        ("project_id", 1, "string"),
        ("trigger_id", 2, "string"),
    ),
    "Dependency": (
        ("empty", 1, "bool"),
        ("git_source", 2, "message Dependency_GitSourceDependency"),
        ("generic_artifact", 3, "message Dependency_GenericArtifactDependency"),
    ),
    "Dependency_GenericArtifactDependency": (
        ("resource", 1, "string"),
        ("dest_path", 2, "string"),
    ),
    "Dependency_GitSourceDependency": (
        ("repository", 1, "message Dependency_GitSourceRepository"),
        ("revision", 2, "string"),
        ("recurse_submodules", 3, "bool"),
        ("depth", 4, "int64"),
        ("dest_path", 5, "string"),
        ("fetch_tags", 6, "bool"),
    ),
    "Dependency_GitSourceRepository": (
        ("url", 1, "string"),
        ("developer_connect", 2, "string"),
    ),
    "DeveloperConnectConfig": (
        ("git_repository_link", 1, "string"),
        ("dir", 2, "string"),
        ("revision", 3, "string"),
    ),
    "DeveloperConnectEventConfig": (
        ("git_repository_link", 1, "string"),
        ("git_repository_link_type", 2, "enum DeveloperConnectEventConfig_GitRepositoryLinkType"),
        ("pull_request", 3, "message PullRequestFilter"),
        ("push", 4, "message PushFilter"),
    ),
    "FileHashes": (("file_hash", 1, "repeated message Hash"),),
    "GetBuildRequest": (
        ("name", 4, "string"),
        ("project_id", 1, "string"),
        ("id", 2, "string"),
    ),
    "GetBuildTriggerRequest": (
        ("name", 3, "string"),
        ("project_id", 1, "string"),
        ("trigger_id", 2, "string"),
    ),
    "GitConfig": (("http", 1, "message GitConfig_HttpConfig"),),
    "GitConfig_HttpConfig": (("proxy_secret_version_name", 1, "string"),),
    "GitFileSource": (
        ("path", 1, "string"),
        ("uri", 2, "string"),
        ("repository", 7, "string"),
        ("repo_type", 3, "enum GitFileSource_RepoType"),
        ("revision", 4, "string"),
        ("github_enterprise_config", 5, "string"),
        ("bitbucket_server_config", 6, "string"),
    ),
    "GitHubEventsConfig": (
        ("installation_id", 1, "int64"),
        ("owner", 6, "string"),
        ("name", 7, "string"),
        ("pull_request", 4, "message PullRequestFilter"),
        ("push", 5, "message PushFilter"),
        ("enterprise_config_resource_name", 10, "string"),
    ),
    "GitRepoSource": (
        ("uri", 1, "string"),
        ("repository", 6, "string"),
        ("ref", 2, "string"),
        ("repo_type", 3, "enum GitFileSource_RepoType"),
        ("github_enterprise_config", 4, "string"),
        ("bitbucket_server_config", 5, "string"),
    ),
    "GitSource": (
        ("url", 1, "string"),
        ("dir", 5, "string"),
        ("revision", 6, "string"),
    ),
    "Hash": (
        ("type", 1, "enum Hash_HashType"),
        ("value", 2, "bytes"),
    ),
    "HttpBody": (
        ("content_type", 1, "string"),
        ("data", 2, "bytes"),
        ("extensions", 3, "repeated message google.protobuf.Any"),
    ),
    "InlineSecret": (
        ("kms_key_name", 1, "string"),
        ("env_map", 2, "map string bytes"),
    ),
    "ListBuildTriggersRequest": (
        ("parent", 4, "string"),
        ("project_id", 1, "string"),
        ("page_size", 2, "int32"),
        ("page_token", 3, "string"),
    ),
    "ListBuildTriggersResponse": (
        ("triggers", 1, "repeated message BuildTrigger"),
        ("next_page_token", 2, "string"),
    ),
    "ListBuildsRequest": (
        ("parent", 9, "string"),
        ("project_id", 1, "string"),
        ("page_size", 2, "int32"),
        ("page_token", 3, "string"),
        ("filter", 8, "string"),
    ),
    "ListBuildsResponse": (
        ("builds", 1, "repeated message Build"),
        ("next_page_token", 2, "string"),
    ),
    "Operation": (
        ("name", 1, "string"),
        ("metadata", 2, "message google.protobuf.Any"),
        ("done", 3, "bool"),
        ("error", 4, "message Status"),
        ("response", 5, "message google.protobuf.Any"),
    ),
    "PubsubConfig": (
        ("subscription", 1, "string"),
        ("topic", 2, "string"),
        ("service_account_email", 3, "string"),
        ("state", 4, "enum PubsubConfig_State"),
    ),
    "PullRequestFilter": (
        ("branch", 2, "string"),
        ("comment_control", 5, "enum PullRequestFilter_CommentControl"),
        ("invert_regex", 6, "bool"),
    ),
    "PushFilter": (
        ("branch", 2, "string"),
        ("tag", 3, "string"),
        ("invert_regex", 4, "bool"),
    ),
    "ReceiveTriggerWebhookRequest": (
        ("name", 5, "string"),
        ("body", 1, "message HttpBody"),
        ("project_id", 2, "string"),
        ("trigger", 3, "string"),
        ("secret", 4, "string"),
    ),
    "ReceiveTriggerWebhookResponse": (),
    "RepoSource": (
        ("project_id", 1, "string"),
        ("repo_name", 2, "string"),
        ("branch_name", 3, "string"),
        ("tag_name", 4, "string"),
        ("commit_sha", 5, "string"),
        ("dir", 7, "string"),
        ("invert_regex", 8, "bool"),
        ("substitutions", 9, "map string string"),
    ),
    "RepositoryEventConfig": (
        ("repository", 1, "string"),
        ("repository_type", 2, "enum RepositoryEventConfig_RepositoryType"),
        ("pull_request", 3, "message PullRequestFilter"),
        ("push", 4, "message PushFilter"),
    ),
    "Results": (
        ("images", 2, "repeated message BuiltImage"),
        ("build_step_images", 3, "repeated string"),
        ("artifact_manifest", 4, "string"),
        ("num_artifacts", 5, "int64"),
        ("build_step_outputs", 6, "repeated bytes"),
        ("build_step_results", 15, "map string message BuildStepResults"),
        ("artifact_timing", 7, "message TimeSpan"),
        ("python_packages", 8, "repeated message UploadedPythonPackage"),
        ("maven_artifacts", 9, "repeated message UploadedMavenArtifact"),
        ("go_modules", 10, "repeated message UploadedGoModule"),
        ("npm_packages", 12, "repeated message UploadedNpmPackage"),
        ("generic_artifacts", 17, "repeated message UploadedGenericArtifact"),
        ("resource_usage", 18, "message BuildResourceUsage"),
    ),
    "RetryBuildRequest": (
        ("name", 3, "string"),
        ("project_id", 1, "string"),
        ("id", 2, "string"),
    ),
    "RunBuildTriggerRequest": (
        ("name", 4, "string"),
        ("project_id", 1, "string"),
        ("trigger_id", 2, "string"),
        ("source", 3, "message RepoSource"),
    ),
    "Secret": (
        ("kms_key_name", 1, "string"),
        ("secret_env", 3, "map string bytes"),
    ),
    "SecretManagerSecret": (
        ("version_name", 1, "string"),
        ("env", 2, "string"),
    ),
    "Secrets": (
        ("secret_manager", 1, "repeated message SecretManagerSecret"),
        ("inline", 2, "repeated message InlineSecret"),
    ),
    "Source": (
        ("storage_source", 2, "message StorageSource"),
        ("repo_source", 3, "message RepoSource"),
        ("git_source", 5, "message GitSource"),
        ("storage_source_manifest", 8, "message StorageSourceManifest"),
        ("connected_repository", 9, "message ConnectedRepository"),
        ("developer_connect_config", 10, "message DeveloperConnectConfig"),
    ),
    "SourceProvenance": (
        ("resolved_storage_source", 3, "message StorageSource"),
        ("resolved_repo_source", 6, "message RepoSource"),
        ("resolved_storage_source_manifest", 9, "message StorageSourceManifest"),
        ("resolved_connected_repository", 10, "message ConnectedRepository"),
        ("resolved_git_source", 11, "message GitSource"),
        ("file_hashes", 4, "map string message FileHashes"),
    ),
    "Status": (
        ("code", 1, "int32"),
        ("message", 2, "string"),
        ("details", 3, "repeated message google.protobuf.Any"),
    ),
    "StepResult": (
        ("name", 1, "string"),
        ("attestation_content", 2, "string"),
        ("attestation_type", 3, "string"),
    ),
    "StorageSource": (
        ("bucket", 1, "string"),
        ("object", 2, "string"),
        ("generation", 3, "int64"),
        ("source_fetcher", 5, "enum StorageSource_SourceFetcher"),
    ),
    "StorageSourceManifest": (
        ("bucket", 1, "string"),
        ("object", 2, "string"),
        ("generation", 3, "int64"),
    ),
    "TimeSpan": (
        ("start_time", 1, "message google.protobuf.Timestamp"),
        ("end_time", 2, "message google.protobuf.Timestamp"),
    ),
    "UpdateBuildTriggerRequest": (
        ("project_id", 1, "string"),
        ("trigger_id", 2, "string"),
        ("trigger", 3, "message BuildTrigger"),
        ("update_mask", 5, "message google.protobuf.FieldMask"),
    ),
    "UploadedGenericArtifact": (
        ("uri", 1, "string"),
        ("artifact_fingerprint", 2, "message FileHashes"),
        ("file_hashes", 3, "map string message FileHashes"),
        ("push_timing", 4, "message TimeSpan"),
        ("artifact_registry_package", 5, "string"),
    ),
    "UploadedGoModule": (
        ("uri", 1, "string"),
        ("file_hashes", 2, "message FileHashes"),
        ("push_timing", 3, "message TimeSpan"),
        ("artifact_registry_package", 4, "string"),
    ),
    "UploadedMavenArtifact": (
        ("uri", 1, "string"),
        ("file_hashes", 2, "message FileHashes"),
        ("push_timing", 3, "message TimeSpan"),
        ("artifact_registry_package", 4, "string"),
    ),
    "UploadedNpmPackage": (
        ("uri", 1, "string"),
        ("file_hashes", 2, "message FileHashes"),
        ("push_timing", 3, "message TimeSpan"),
        ("artifact_registry_package", 7, "string"),
    ),
    "UploadedPythonPackage": (
        ("uri", 1, "string"),
        ("file_hashes", 2, "message FileHashes"),
        ("push_timing", 3, "message TimeSpan"),
        ("artifact_registry_package", 4, "string"),
    ),
    "Volume": (
        ("name", 1, "string"),
        ("path", 2, "string"),
    ),
    "WebhookConfig": (
        ("secret", 3, "string"),
        ("state", 4, "enum WebhookConfig_State"),
    ),
}

ENUMS: Final[dict[str, tuple[tuple[str, int], ...]]] = {
    "ApprovalResult_Decision": (
        ("DECISION_UNSPECIFIED", 0),
        ("APPROVED", 1),
        ("REJECTED", 2),
    ),
    "BuildApproval_State": (
        ("STATE_UNSPECIFIED", 0),
        ("PENDING", 1),
        ("APPROVED", 2),
        ("REJECTED", 3),
        ("CANCELLED", 5),
    ),
    "BuildOptions_DefaultLogsBucketBehavior": (
        ("DEFAULT_LOGS_BUCKET_BEHAVIOR_UNSPECIFIED", 0),
        ("REGIONAL_USER_OWNED_BUCKET", 1),
        ("LEGACY_BUCKET", 2),
    ),
    "BuildOptions_LogStreamingOption": (
        ("STREAM_DEFAULT", 0),
        ("STREAM_ON", 1),
        ("STREAM_OFF", 2),
    ),
    "BuildOptions_LoggingMode": (
        ("LOGGING_UNSPECIFIED", 0),
        ("LEGACY", 1),
        ("GCS_ONLY", 2),
        ("STACKDRIVER_ONLY", 3),
        ("CLOUD_LOGGING_ONLY", 5),
        ("NONE", 4),
    ),
    "BuildOptions_MachineType": (
        ("UNSPECIFIED", 0),
        ("N1_HIGHCPU_8", 1),
        ("N1_HIGHCPU_32", 2),
        ("E2_HIGHCPU_8", 5),
        ("E2_HIGHCPU_32", 6),
        ("E2_MEDIUM", 7),
        ("E2_STANDARD_2", 11),
    ),
    "BuildOptions_SubstitutionOption": (
        ("MUST_MATCH", 0),
        ("ALLOW_LOOSE", 1),
    ),
    "BuildOptions_VerifyOption": (
        ("NOT_VERIFIED", 0),
        ("VERIFIED", 1),
        ("BEST_EFFORT", 3),
    ),
    "BuildTrigger_IncludeBuildLogs": (
        ("INCLUDE_BUILD_LOGS_UNSPECIFIED", 0),
        ("INCLUDE_BUILD_LOGS_WITH_STATUS", 1),
    ),
    "Build_FailureInfo_FailureType": (
        ("FAILURE_TYPE_UNSPECIFIED", 0),
        ("PUSH_FAILED", 1),
        ("PUSH_IMAGE_NOT_FOUND", 2),
        ("PUSH_NOT_AUTHORIZED", 3),
        ("LOGGING_FAILURE", 4),
        ("USER_BUILD_STEP", 5),
        ("FETCH_SOURCE_FAILED", 6),
    ),
    "Build_Status": (
        ("STATUS_UNKNOWN", 0),
        ("PENDING", 10),
        ("QUEUED", 1),
        ("WORKING", 2),
        ("SUCCESS", 3),
        ("FAILURE", 4),
        ("INTERNAL_ERROR", 5),
        ("TIMEOUT", 6),
        ("CANCELLED", 7),
        ("EXPIRED", 9),
    ),
    "Build_Warning_Priority": (
        ("PRIORITY_UNSPECIFIED", 0),
        ("INFO", 1),
        ("WARNING", 2),
        ("ALERT", 3),
    ),
    "BuiltImage_OCIMediaType": (
        ("OCI_MEDIA_TYPE_UNSPECIFIED", 0),
        ("IMAGE_MANIFEST", 1),
        ("IMAGE_INDEX", 2),
    ),
    "DeveloperConnectEventConfig_GitRepositoryLinkType": (
        ("GIT_REPOSITORY_LINK_TYPE_UNSPECIFIED", 0),
        ("GITHUB", 1),
        ("GITHUB_ENTERPRISE", 2),
        ("GITLAB", 3),
        ("GITLAB_ENTERPRISE", 4),
        ("BITBUCKET_DATA_CENTER", 5),
        ("BITBUCKET_CLOUD", 6),
    ),
    "EventType": (
        ("EVENT_TYPE_UNSPECIFIED", 0),
        ("REPO", 1),
        ("WEBHOOK", 2),
        ("PUBSUB", 3),
        ("MANUAL", 4),
    ),
    "GitFileSource_RepoType": (
        ("UNKNOWN", 0),
        ("CLOUD_SOURCE_REPOSITORIES", 1),
        ("GITHUB", 2),
        ("BITBUCKET_SERVER", 3),
        ("GITLAB", 4),
        ("BITBUCKET_CLOUD", 5),
    ),
    "Hash_HashType": (
        ("NONE", 0),
        ("SHA256", 1),
        ("MD5", 2),
        ("GO_MODULE_H1", 3),
        ("SHA512", 4),
        ("DIRSUM_SHA256", 5),
    ),
    "MachineSeries": (
        ("MACHINE_SERIES_UNSPECIFIED", 0),
        ("MACHINE_SERIES_E", 1),
        ("MACHINE_SERIES_N", 2),
        ("MACHINE_SERIES_C", 3),
    ),
    "PubsubConfig_State": (
        ("STATE_UNSPECIFIED", 0),
        ("OK", 1),
        ("SUBSCRIPTION_DELETED", 2),
        ("TOPIC_DELETED", 3),
        ("SUBSCRIPTION_MISCONFIGURED", 4),
    ),
    "PullRequestFilter_CommentControl": (
        ("COMMENTS_DISABLED", 0),
        ("COMMENTS_ENABLED", 1),
        ("COMMENTS_ENABLED_FOR_EXTERNAL_CONTRIBUTORS_ONLY", 2),
    ),
    "RepositoryEventConfig_RepositoryType": (
        ("REPOSITORY_TYPE_UNSPECIFIED", 0),
        ("GITHUB", 1),
        ("GITHUB_ENTERPRISE", 2),
        ("GITLAB_ENTERPRISE", 3),
        ("BITBUCKET_DATA_CENTER", 4),
        ("BITBUCKET_CLOUD", 5),
    ),
    "StorageSource_SourceFetcher": (
        ("SOURCE_FETCHER_UNSPECIFIED", 0),
        ("GSUTIL", 1),
        ("GCS_FETCHER", 2),
    ),
    "WebhookConfig_State": (
        ("STATE_UNSPECIFIED", 0),
        ("OK", 1),
        ("SECRET_DELETED", 2),
    ),
}


@dataclass(frozen=True)
class Route:
    """The REST call one method means. With `key`, the call is on one resource, named by `name` or
    by `projectId` and the field `key`; without it, on the collection, named by `parent` or
    `projectId`. `sub` is the request field that is the body, and `query` are the request fields
    that the REST route reads as query values."""

    verb: str
    collection: str
    key: str = ""
    tail: str = ""
    sub: str = ""
    query: tuple[str, ...] = ()


_PAGE = ("pageSize", "pageToken")

ROUTES: Final[dict[str, Route]] = {
    "CreateBuild": Route("POST", "builds", sub="build"),
    "GetBuild": Route("GET", "builds", "id"),
    "ListBuilds": Route("GET", "builds", query=(*_PAGE, "filter")),
    "CancelBuild": Route("POST", "builds", "id", ":cancel"),
    "RetryBuild": Route("POST", "builds", "id", ":retry"),
    "ApproveBuild": Route("POST", "builds", "id", ":approve"),
    "CreateBuildTrigger": Route("POST", "triggers", sub="trigger"),
    "GetBuildTrigger": Route("GET", "triggers", "triggerId"),
    "ListBuildTriggers": Route("GET", "triggers", query=_PAGE),
    "DeleteBuildTrigger": Route("DELETE", "triggers", "triggerId"),
    "UpdateBuildTrigger": Route(
        "PATCH", "triggers", "triggerId", sub="trigger", query=("updateMask",)
    ),
    "RunBuildTrigger": Route("POST", "triggers", "triggerId", ":run", sub="source"),
    "ReceiveTriggerWebhook": Route("POST", "triggers", "trigger", ":webhook"),
}

_ID = "[^/]+"
_PARENT = f"projects/{_ID}(/locations/{_ID})?"


def _resource(route: Route, body: Mapping[str, Any]) -> str:
    """The resource name the request means. An update's name is inside the trigger it changes."""
    if not route.key:
        name, shape = str(body.get("parent", "")), _PARENT
        ids = [str(body.get("projectId", ""))]
    else:
        named = body.get("trigger", {}).get("resourceName") if route.verb == "PATCH" else None
        name = str(named or body.get("name", ""))
        shape = f"{_PARENT}/{route.collection}/{_ID}"
        ids = [str(body.get("projectId", "")), str(body.get(route.key, ""))]
    if not name and all(ids) and not any("/" in part for part in ids):
        name = f"projects/{ids[0]}"
        if route.key:
            name += f"/{route.collection}/{ids[1]}"
    if re.fullmatch(shape, name) is None:
        raise Refused("NOT_FOUND", UNKNOWN, 404)
    return name


def form(path: str, body: Mapping[str, Any]) -> tuple[str, str, str, dict[str, Any]]:
    """The REST method, path, query string and body of one gRPC call with this JSON request."""
    route = ROUTES[path.rsplit("/", 1)[1]]
    raw_path = f"/v1/{quote(_resource(route, body), safe='/')}"
    if not route.key:
        raw_path += f"/{route.collection}"
    query = urlencode({key: body[key] for key in route.query if key in body})
    payload = dict(body.get(route.sub, {})) if route.sub else {}
    return route.verb, raw_path + route.tail, query, payload


@cache
def _classes() -> dict[str, type[Message]]:
    """The message classes of the tables, built once, at first use."""
    return messages.build(
        PACKAGE, "google/devtools/cloudbuild/v1/serve_table.proto", MESSAGES, ENUMS
    )


def _cls(name: str) -> type[Message]:
    if name == EMPTY:
        return empty_pb2.Empty
    return _classes()["Operation" if name == LRO else name]


def packed_of(reply: Mapping[str, Any]) -> dict[str, type[Message]]:
    """For each Any field of a build operation's reply, its class. The door puts an "@type" only on
    the metadata of a trigger's run, so an operation whose metadata holds a build is a build
    operation too: its metadata is BuildOperationMetadata and its response is the Build."""
    metadata = reply.get("metadata")
    if not isinstance(metadata, Mapping) or "build" not in metadata:
        return {}
    return {"metadata": _cls("BuildOperationMetadata"), "response": _cls("Build")}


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
        return rest.message_of(reply, method.response, packed_of(reply))

    return call


def grpc_handlers(
    sessions: async_sessionmaker[AsyncSession], settings: Settings
) -> list[grpc.GenericRpcHandler]:
    """The gRPC service of Cloud Build v1, for the server to add; not the operations service."""
    invoke = rest.invoke(
        sessions,
        settings,
        form,
        google_functions.answer,
        store=google_functions.STORE,
        internal=google_functions.INTERNAL,
    )
    handlers: list[grpc.GenericRpcHandler] = []
    for service, (_, rows) in SERVICES.items():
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
