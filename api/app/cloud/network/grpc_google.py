"""The gRPC services of Google's API Gateway and Certificate Manager (v1).

The official Python clients of these two services speak gRPC. Each call is turned into the REST
call it means and answered by `google.answer`, as the JSON door is, so the switch, key and location
checks and the errors are the same. A refusal ends the call with the gRPC status of its HTTP
status, as `app/cloud/grpc/calls.py` maps it for every part.

The tables turn a protobuf message into that JSON form, and back, so the field names, numbers and
types here must match the .proto files named below. They have the format of
`app/cloud/grpc/messages.py`. `google.longrunning.Operations` is not served here: one service for
every part is in `app/cloud/grpc/operations.py`.

Facts were read on 2027-01-01 from the googleapis repository at its master branch; see
`docs/cloud/network-google.md`, section "gRPC tables".
"""

from collections.abc import Awaitable, Callable, Mapping
from functools import cache
from typing import Any, Final
from urllib.parse import quote, urlencode

import grpc
from google.protobuf import empty_pb2, json_format
from google.protobuf.message import Message
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.cloud.call import Refused
from app.cloud.grpc import calls, rest
from app.cloud.grpc.messages import Field, build
from app.cloud.network import google
from app.config import Settings

GOOGLEAPIS = "https://github.com/googleapis/googleapis/blob/master/"
APIGATEWAY_PROTO: Final = GOOGLEAPIS + "google/cloud/apigateway/v1/apigateway.proto"
APIGATEWAY_SERVICE_PROTO: Final = GOOGLEAPIS + "google/cloud/apigateway/v1/apigateway_service.proto"
CERTMANAGER_PROTO: Final = (
    GOOGLEAPIS + "google/cloud/certificatemanager/v1/certificate_manager.proto"
)
CERTMANAGER_ISSUANCE_PROTO: Final = (
    GOOGLEAPIS + "google/cloud/certificatemanager/v1/certificate_issuance_config.proto"
)
CERTMANAGER_TRUST_PROTO: Final = (
    GOOGLEAPIS + "google/cloud/certificatemanager/v1/trust_config.proto"
)

LRO = "google.longrunning.Operation"
EMPTY = "google.protobuf.Empty"

# service name -> (address of its .proto, ((method, request, response), ...))
SERVICES: Final[dict[str, tuple[str, tuple[tuple[str, str, str], ...]]]] = {
    "google.cloud.apigateway.v1.ApiGatewayService": (
        APIGATEWAY_SERVICE_PROTO,
        (
            ("ListGateways", "ListGatewaysRequest", "ListGatewaysResponse"),
            ("GetGateway", "GetGatewayRequest", "Gateway"),
            ("CreateGateway", "CreateGatewayRequest", LRO),
            ("UpdateGateway", "UpdateGatewayRequest", LRO),
            ("DeleteGateway", "DeleteGatewayRequest", LRO),
            ("ListApis", "ListApisRequest", "ListApisResponse"),
            ("GetApi", "GetApiRequest", "Api"),
            ("CreateApi", "CreateApiRequest", LRO),
            ("UpdateApi", "UpdateApiRequest", LRO),
            ("DeleteApi", "DeleteApiRequest", LRO),
            ("ListApiConfigs", "ListApiConfigsRequest", "ListApiConfigsResponse"),
            ("GetApiConfig", "GetApiConfigRequest", "ApiConfig"),
            ("CreateApiConfig", "CreateApiConfigRequest", LRO),
            ("UpdateApiConfig", "UpdateApiConfigRequest", LRO),
            ("DeleteApiConfig", "DeleteApiConfigRequest", LRO),
        ),
    ),
    "google.cloud.certificatemanager.v1.CertificateManager": (
        CERTMANAGER_PROTO,
        (
            ("ListCertificates", "ListCertificatesRequest", "ListCertificatesResponse"),
            ("GetCertificate", "GetCertificateRequest", "Certificate"),
            ("CreateCertificate", "CreateCertificateRequest", LRO),
            ("UpdateCertificate", "UpdateCertificateRequest", LRO),
            ("DeleteCertificate", "DeleteCertificateRequest", LRO),
            ("ListCertificateMaps", "ListCertificateMapsRequest", "ListCertificateMapsResponse"),
            ("GetCertificateMap", "GetCertificateMapRequest", "CertificateMap"),
            ("CreateCertificateMap", "CreateCertificateMapRequest", LRO),
            ("UpdateCertificateMap", "UpdateCertificateMapRequest", LRO),
            ("DeleteCertificateMap", "DeleteCertificateMapRequest", LRO),
            (
                "ListCertificateMapEntries",
                "ListCertificateMapEntriesRequest",
                "ListCertificateMapEntriesResponse",
            ),
            ("GetCertificateMapEntry", "GetCertificateMapEntryRequest", "CertificateMapEntry"),
            ("CreateCertificateMapEntry", "CreateCertificateMapEntryRequest", LRO),
            ("UpdateCertificateMapEntry", "UpdateCertificateMapEntryRequest", LRO),
            ("DeleteCertificateMapEntry", "DeleteCertificateMapEntryRequest", LRO),
            (
                "ListDnsAuthorizations",
                "ListDnsAuthorizationsRequest",
                "ListDnsAuthorizationsResponse",
            ),
            ("GetDnsAuthorization", "GetDnsAuthorizationRequest", "DnsAuthorization"),
            ("CreateDnsAuthorization", "CreateDnsAuthorizationRequest", LRO),
            ("UpdateDnsAuthorization", "UpdateDnsAuthorizationRequest", LRO),
            ("DeleteDnsAuthorization", "DeleteDnsAuthorizationRequest", LRO),
            (
                "ListCertificateIssuanceConfigs",
                "ListCertificateIssuanceConfigsRequest",
                "ListCertificateIssuanceConfigsResponse",
            ),
            (
                "GetCertificateIssuanceConfig",
                "GetCertificateIssuanceConfigRequest",
                "CertificateIssuanceConfig",
            ),
            ("CreateCertificateIssuanceConfig", "CreateCertificateIssuanceConfigRequest", LRO),
            ("UpdateCertificateIssuanceConfig", "UpdateCertificateIssuanceConfigRequest", LRO),
            ("DeleteCertificateIssuanceConfig", "DeleteCertificateIssuanceConfigRequest", LRO),
            ("ListTrustConfigs", "ListTrustConfigsRequest", "ListTrustConfigsResponse"),
            ("GetTrustConfig", "GetTrustConfigRequest", "TrustConfig"),
            ("CreateTrustConfig", "CreateTrustConfigRequest", LRO),
            ("UpdateTrustConfig", "UpdateTrustConfigRequest", LRO),
            ("DeleteTrustConfig", "DeleteTrustConfigRequest", LRO),
        ),
    ),
}

TIMESTAMP = "message google.protobuf.Timestamp"
MASK = "message google.protobuf.FieldMask"
LABELS = "map string string"
PAGE = (
    ("parent", 1, "string"),
    ("page_size", 2, "int32"),
    ("page_token", 3, "string"),
    ("filter", 4, "string"),
    ("order_by", 5, "string"),
)
PAGE_NAMES = ("unreachable_locations", 3, "repeated string")
CERT_PAGE_NAMES = ("unreachable", 3, "repeated string")
# google.longrunning.Operation and google.rpc.Status, which each package of long-running calls
# needs in its own pool.
OPERATION = (
    ("name", 1, "string"),
    ("metadata", 2, "message google.protobuf.Any"),
    ("done", 3, "bool"),
    ("error", 4, "message Status"),
    ("response", 5, "message google.protobuf.Any"),
)
STATUS = (
    ("code", 1, "int32"),
    ("message", 2, "string"),
    ("details", 3, "repeated message google.protobuf.Any"),
)

# message name -> ((field name, number, type), ...), and enum name -> ((value name, number), ...)
GATEWAY_MESSAGES: Final[dict[str, tuple[Field, ...]]] = {
    "Operation": OPERATION,
    "Status": STATUS,
    "ListGatewaysRequest": PAGE,
    "ListGatewaysResponse": (
        ("gateways", 1, "repeated message Gateway"),
        ("next_page_token", 2, "string"),
        PAGE_NAMES,
    ),
    "GetGatewayRequest": (("name", 1, "string"),),
    "CreateGatewayRequest": (
        ("parent", 1, "string"),
        ("gateway_id", 2, "string"),
        ("gateway", 3, "message Gateway"),
    ),
    "UpdateGatewayRequest": (
        ("update_mask", 1, MASK),
        ("gateway", 2, "message Gateway"),
    ),
    "DeleteGatewayRequest": (("name", 1, "string"),),
    "Gateway": (
        ("name", 1, "string"),
        ("create_time", 2, TIMESTAMP),
        ("update_time", 3, TIMESTAMP),
        ("labels", 4, LABELS),
        ("display_name", 5, "string"),
        ("api_config", 6, "string"),
        ("state", 7, "enum Gateway_State"),
        ("default_hostname", 9, "string"),
        ("streaming_mode", 11, "enum Gateway_StreamingMode"),
        ("effective_streaming_mode", 12, "enum Gateway_EffectiveStreamingMode"),
    ),
    "ListApisRequest": PAGE,
    "ListApisResponse": (
        ("apis", 1, "repeated message Api"),
        ("next_page_token", 2, "string"),
        PAGE_NAMES,
    ),
    "GetApiRequest": (("name", 1, "string"),),
    "CreateApiRequest": (
        ("parent", 1, "string"),
        ("api_id", 2, "string"),
        ("api", 3, "message Api"),
    ),
    "UpdateApiRequest": (
        ("update_mask", 1, MASK),
        ("api", 2, "message Api"),
    ),
    "DeleteApiRequest": (("name", 1, "string"),),
    "Api": (
        ("name", 1, "string"),
        ("create_time", 2, TIMESTAMP),
        ("update_time", 3, TIMESTAMP),
        ("labels", 4, LABELS),
        ("display_name", 5, "string"),
        ("managed_service", 7, "string"),
        ("state", 12, "enum Api_State"),
    ),
    "ListApiConfigsRequest": PAGE,
    "ListApiConfigsResponse": (
        ("api_configs", 1, "repeated message ApiConfig"),
        ("next_page_token", 2, "string"),
        PAGE_NAMES,
    ),
    "GetApiConfigRequest": (
        ("name", 1, "string"),
        ("view", 3, "enum GetApiConfigRequest_ConfigView"),
    ),
    "CreateApiConfigRequest": (
        ("parent", 1, "string"),
        ("api_config_id", 2, "string"),
        ("api_config", 3, "message ApiConfig"),
    ),
    "UpdateApiConfigRequest": (
        ("update_mask", 1, MASK),
        ("api_config", 2, "message ApiConfig"),
    ),
    "DeleteApiConfigRequest": (("name", 1, "string"),),
    "ApiConfig": (
        ("name", 1, "string"),
        ("create_time", 2, TIMESTAMP),
        ("update_time", 3, TIMESTAMP),
        ("labels", 4, LABELS),
        ("display_name", 5, "string"),
        ("service_config_id", 12, "string"),
        ("state", 8, "enum ApiConfig_State"),
        ("openapi_documents", 9, "repeated message ApiConfig_OpenApiDocument"),
        ("grpc_services", 10, "repeated message ApiConfig_GrpcServiceDefinition"),
        ("managed_service_configs", 11, "repeated message ApiConfig_File"),
        ("gateway_service_account", 14, "string"),
    ),
    "ApiConfig_File": (
        ("path", 1, "string"),
        ("contents", 2, "bytes"),
    ),
    "ApiConfig_OpenApiDocument": (("document", 1, "message ApiConfig_File"),),
    "ApiConfig_GrpcServiceDefinition": (
        ("file_descriptor_set", 1, "message ApiConfig_File"),
        ("source", 2, "repeated message ApiConfig_File"),
    ),
    "OperationMetadata": (
        ("create_time", 1, TIMESTAMP),
        ("end_time", 2, TIMESTAMP),
        ("target", 3, "string"),
        ("verb", 4, "string"),
        ("status_message", 5, "string"),
        ("requested_cancellation", 6, "bool"),
        ("api_version", 7, "string"),
        ("diagnostics", 8, "repeated message OperationMetadata_Diagnostic"),
    ),
    "OperationMetadata_Diagnostic": (
        ("location", 1, "string"),
        ("message", 2, "string"),
    ),
}

GATEWAY_ENUMS: Final[dict[str, tuple[tuple[str, int], ...]]] = {
    "Gateway_State": (
        ("STATE_UNSPECIFIED", 0),
        ("CREATING", 1),
        ("ACTIVE", 2),
        ("FAILED", 3),
        ("DELETING", 4),
        ("UPDATING", 5),
    ),
    "Gateway_StreamingMode": (
        ("STREAMING_MODE_UNSPECIFIED", 0),
        ("STREAMING_MODE_ENABLED", 1),
    ),
    "Gateway_EffectiveStreamingMode": (
        ("EFFECTIVE_STREAMING_MODE_UNSPECIFIED", 0),
        ("EFFECTIVE_STREAMING_MODE_DISABLED", 1),
        ("EFFECTIVE_STREAMING_MODE_ENABLED", 2),
    ),
    "Api_State": (
        ("STATE_UNSPECIFIED", 0),
        ("CREATING", 1),
        ("ACTIVE", 2),
        ("FAILED", 3),
        ("DELETING", 4),
        ("UPDATING", 5),
    ),
    "GetApiConfigRequest_ConfigView": (
        ("CONFIG_VIEW_UNSPECIFIED", 0),
        ("BASIC", 1),
        ("FULL", 2),
    ),
    "ApiConfig_State": (
        ("STATE_UNSPECIFIED", 0),
        ("CREATING", 1),
        ("ACTIVE", 2),
        ("FAILED", 3),
        ("DELETING", 4),
        ("UPDATING", 5),
        ("ACTIVATING", 6),
    ),
}

CERTMANAGER_MESSAGES: Final[dict[str, tuple[Field, ...]]] = {
    "Operation": OPERATION,
    "Status": STATUS,
    # The same as API Gateway's, without its diagnostics.
    "OperationMetadata": (
        ("create_time", 1, TIMESTAMP),
        ("end_time", 2, TIMESTAMP),
        ("target", 3, "string"),
        ("verb", 4, "string"),
        ("status_message", 5, "string"),
        ("requested_cancellation", 6, "bool"),
        ("api_version", 7, "string"),
    ),
    "ListCertificatesRequest": PAGE,
    "ListCertificatesResponse": (
        ("certificates", 1, "repeated message Certificate"),
        ("next_page_token", 2, "string"),
        CERT_PAGE_NAMES,
    ),
    "GetCertificateRequest": (("name", 1, "string"),),
    "CreateCertificateRequest": (
        ("parent", 1, "string"),
        ("certificate_id", 2, "string"),
        ("certificate", 3, "message Certificate"),
    ),
    "UpdateCertificateRequest": (
        ("certificate", 1, "message Certificate"),
        ("update_mask", 2, MASK),
    ),
    "DeleteCertificateRequest": (("name", 1, "string"),),
    "Certificate": (
        ("name", 1, "string"),
        ("create_time", 2, TIMESTAMP),
        ("update_time", 3, TIMESTAMP),
        ("labels", 4, LABELS),
        ("san_dnsnames", 6, "repeated string"),
        ("expire_time", 7, TIMESTAMP),
        ("description", 8, "string"),
        ("pem_certificate", 9, "string"),
        ("scope", 12, "enum Certificate_Scope"),
        ("used_by", 15, "repeated message Certificate_UsedBy"),
        ("tags", 17, LABELS),
        ("self_managed", 5, "message Certificate_SelfManagedCertificate"),
        ("managed", 11, "message Certificate_ManagedCertificate"),
        ("managed_identity", 18, "message Certificate_ManagedIdentityCertificate"),
    ),
    "Certificate_SelfManagedCertificate": (
        ("pem_certificate", 1, "string"),
        ("pem_private_key", 2, "string"),
    ),
    "Certificate_ManagedCertificate": (
        ("domains", 1, "repeated string"),
        ("dns_authorizations", 2, "repeated string"),
        ("provisioning_issue", 3, "message Certificate_ManagedCertificate_ProvisioningIssue"),
        ("state", 4, "enum Certificate_ManagedCertificate_State"),
        (
            "authorization_attempt_info",
            5,
            "repeated message Certificate_ManagedCertificate_AuthorizationAttemptInfo",
        ),
        ("issuance_config", 6, "string"),
    ),
    "Certificate_ManagedCertificate_ProvisioningIssue": (
        ("reason", 1, "enum Certificate_ManagedCertificate_ProvisioningIssue_Reason"),
        ("details", 2, "string"),
    ),
    "Certificate_ManagedCertificate_AuthorizationAttemptInfo": (
        ("domain", 1, "string"),
        ("state", 2, "enum Certificate_ManagedCertificate_AuthorizationAttemptInfo_State"),
        (
            "failure_reason",
            3,
            "enum Certificate_ManagedCertificate_AuthorizationAttemptInfo_FailureReason",
        ),
        ("details", 4, "string"),
        ("attempt_time", 5, TIMESTAMP),
        (
            "troubleshooting",
            6,
            "message Certificate_ManagedCertificate_AuthorizationAttemptInfo_Troubleshooting",
        ),
    ),
    "Certificate_ManagedCertificate_AuthorizationAttemptInfo_Troubleshooting": (
        (
            "issues",
            1,
            (
                "repeated enum Certificate_ManagedCertificate_"
                "AuthorizationAttemptInfo_Troubleshooting_Issue"
            ),
        ),
        (
            "cname",
            2,
            "message Certificate_ManagedCertificate_AuthorizationAttemptInfo_Troubleshooting_CNAME",
        ),
        (
            "ips",
            3,
            "message Certificate_ManagedCertificate_AuthorizationAttemptInfo_Troubleshooting_IPs",
        ),
    ),
    "Certificate_ManagedCertificate_AuthorizationAttemptInfo_Troubleshooting_CNAME": (
        ("name", 1, "string"),
        ("expected_data", 2, "string"),
        ("resolved_data", 3, "repeated string"),
    ),
    "Certificate_ManagedCertificate_AuthorizationAttemptInfo_Troubleshooting_IPs": (
        ("serving", 1, "repeated string"),
        ("serving_on_alt_ports", 2, "repeated string"),
        ("resolved", 3, "repeated string"),
    ),
    "Certificate_ManagedIdentityCertificate": (
        ("identity", 1, "string"),
        ("state", 2, "enum Certificate_ManagedCertificate_State"),
        ("provisioning_issue", 3, "message Certificate_ManagedCertificate_ProvisioningIssue"),
    ),
    "Certificate_UsedBy": (("name", 1, "string"),),
    "ListCertificateMapsRequest": PAGE,
    "ListCertificateMapsResponse": (
        ("certificate_maps", 1, "repeated message CertificateMap"),
        ("next_page_token", 2, "string"),
        CERT_PAGE_NAMES,
    ),
    "GetCertificateMapRequest": (("name", 1, "string"),),
    "CreateCertificateMapRequest": (
        ("parent", 1, "string"),
        ("certificate_map_id", 2, "string"),
        ("certificate_map", 3, "message CertificateMap"),
    ),
    "UpdateCertificateMapRequest": (
        ("certificate_map", 1, "message CertificateMap"),
        ("update_mask", 2, MASK),
    ),
    "DeleteCertificateMapRequest": (("name", 1, "string"),),
    "CertificateMap": (
        ("name", 1, "string"),
        ("create_time", 2, TIMESTAMP),
        ("labels", 3, LABELS),
        ("gclb_targets", 4, "repeated message CertificateMap_GclbTarget"),
        ("update_time", 6, TIMESTAMP),
        ("description", 5, "string"),
        ("tags", 7, LABELS),
    ),
    "CertificateMap_GclbTarget": (
        ("target_https_proxy", 1, "string"),
        ("ip_configs", 2, "repeated message CertificateMap_GclbTarget_IpConfig"),
        ("target_ssl_proxy", 3, "string"),
    ),
    "CertificateMap_GclbTarget_IpConfig": (
        ("ip_address", 1, "string"),
        ("ports", 3, "repeated uint32"),
    ),
    "ListCertificateMapEntriesRequest": PAGE,
    "ListCertificateMapEntriesResponse": (
        ("certificate_map_entries", 1, "repeated message CertificateMapEntry"),
        ("next_page_token", 2, "string"),
        CERT_PAGE_NAMES,
    ),
    "GetCertificateMapEntryRequest": (("name", 1, "string"),),
    "CreateCertificateMapEntryRequest": (
        ("parent", 1, "string"),
        ("certificate_map_entry_id", 2, "string"),
        ("certificate_map_entry", 3, "message CertificateMapEntry"),
    ),
    "UpdateCertificateMapEntryRequest": (
        ("certificate_map_entry", 1, "message CertificateMapEntry"),
        ("update_mask", 2, MASK),
    ),
    "DeleteCertificateMapEntryRequest": (("name", 1, "string"),),
    "CertificateMapEntry": (
        ("name", 1, "string"),
        ("create_time", 2, TIMESTAMP),
        ("update_time", 3, TIMESTAMP),
        ("labels", 4, LABELS),
        ("hostname", 5, "string"),
        ("certificates", 7, "repeated string"),
        ("state", 8, "enum ServingState"),
        ("description", 9, "string"),
        ("matcher", 10, "enum CertificateMapEntry_Matcher"),
    ),
    "ListDnsAuthorizationsRequest": PAGE,
    "ListDnsAuthorizationsResponse": (
        ("dns_authorizations", 1, "repeated message DnsAuthorization"),
        ("next_page_token", 2, "string"),
        CERT_PAGE_NAMES,
    ),
    "GetDnsAuthorizationRequest": (("name", 1, "string"),),
    "CreateDnsAuthorizationRequest": (
        ("parent", 1, "string"),
        ("dns_authorization_id", 2, "string"),
        ("dns_authorization", 3, "message DnsAuthorization"),
    ),
    "UpdateDnsAuthorizationRequest": (
        ("dns_authorization", 1, "message DnsAuthorization"),
        ("update_mask", 2, MASK),
    ),
    "DeleteDnsAuthorizationRequest": (("name", 1, "string"),),
    "DnsAuthorization": (
        ("name", 1, "string"),
        ("create_time", 2, TIMESTAMP),
        ("update_time", 3, TIMESTAMP),
        ("labels", 4, LABELS),
        ("description", 5, "string"),
        ("domain", 6, "string"),
        ("dns_resource_record", 10, "message DnsAuthorization_DnsResourceRecord"),
        ("type", 11, "enum DnsAuthorization_Type"),
        ("tags", 12, LABELS),
    ),
    "DnsAuthorization_DnsResourceRecord": (
        ("name", 1, "string"),
        ("type", 2, "string"),
        ("data", 3, "string"),
    ),
    "ListCertificateIssuanceConfigsRequest": PAGE,
    "ListCertificateIssuanceConfigsResponse": (
        ("certificate_issuance_configs", 1, "repeated message CertificateIssuanceConfig"),
        ("next_page_token", 2, "string"),
        CERT_PAGE_NAMES,
    ),
    "GetCertificateIssuanceConfigRequest": (("name", 1, "string"),),
    "CreateCertificateIssuanceConfigRequest": (
        ("parent", 1, "string"),
        ("certificate_issuance_config_id", 2, "string"),
        ("certificate_issuance_config", 3, "message CertificateIssuanceConfig"),
    ),
    "UpdateCertificateIssuanceConfigRequest": (
        ("certificate_issuance_config", 1, "message CertificateIssuanceConfig"),
        ("update_mask", 2, MASK),
    ),
    "DeleteCertificateIssuanceConfigRequest": (("name", 1, "string"),),
    "CertificateIssuanceConfig": (
        ("name", 1, "string"),
        ("create_time", 2, TIMESTAMP),
        ("update_time", 3, TIMESTAMP),
        ("labels", 4, LABELS),
        ("description", 5, "string"),
        ("lifetime", 7, "message google.protobuf.Duration"),
        (
            "certificate_authority_config",
            6,
            "message CertificateIssuanceConfig_CertificateAuthorityConfig",
        ),
        ("rotation_window_percentage", 8, "int32"),
        ("key_algorithm", 9, "enum CertificateIssuanceConfig_KeyAlgorithm"),
        ("tags", 10, LABELS),
    ),
    "CertificateIssuanceConfig_CertificateAuthorityConfig": (
        (
            "certificate_authority_service_config",
            1,
            (
                "message CertificateIssuanceConfig_CertificateAuthorityConfig_"
                "CertificateAuthorityServiceConfig"
            ),
        ),
    ),
    "CertificateIssuanceConfig_CertificateAuthorityConfig_CertificateAuthorityServiceConfig": (
        ("ca_pool", 1, "string"),
    ),
    "ListTrustConfigsRequest": PAGE,
    "ListTrustConfigsResponse": (
        ("trust_configs", 1, "repeated message TrustConfig"),
        ("next_page_token", 2, "string"),
        CERT_PAGE_NAMES,
    ),
    "GetTrustConfigRequest": (("name", 1, "string"),),
    "CreateTrustConfigRequest": (
        ("parent", 1, "string"),
        ("trust_config_id", 2, "string"),
        ("trust_config", 3, "message TrustConfig"),
    ),
    "UpdateTrustConfigRequest": (
        ("trust_config", 1, "message TrustConfig"),
        ("update_mask", 2, MASK),
    ),
    "DeleteTrustConfigRequest": (
        ("name", 1, "string"),
        ("etag", 2, "string"),
    ),
    "TrustConfig": (
        ("name", 1, "string"),
        ("create_time", 2, TIMESTAMP),
        ("update_time", 3, TIMESTAMP),
        ("labels", 4, LABELS),
        ("description", 5, "string"),
        ("etag", 6, "string"),
        ("spiffe_trust_stores", 7, "map string message TrustConfig_TrustStore"),
        ("trust_stores", 8, "repeated message TrustConfig_TrustStore"),
        ("allowlisted_certificates", 9, "repeated message TrustConfig_AllowlistedCertificate"),
        ("tags", 10, LABELS),
    ),
    "TrustConfig_TrustAnchor": (("pem_certificate", 1, "string"),),
    "TrustConfig_IntermediateCA": (("pem_certificate", 1, "string"),),
    "TrustConfig_TrustStore": (
        ("trust_anchors", 1, "repeated message TrustConfig_TrustAnchor"),
        ("intermediate_cas", 2, "repeated message TrustConfig_IntermediateCA"),
    ),
    "TrustConfig_AllowlistedCertificate": (("pem_certificate", 1, "string"),),
}

CERTMANAGER_ENUMS: Final[dict[str, tuple[tuple[str, int], ...]]] = {
    "Certificate_Scope": (
        ("DEFAULT", 0),
        ("EDGE_CACHE", 1),
        ("ALL_REGIONS", 2),
        ("CLIENT_AUTH", 3),
    ),
    "Certificate_ManagedCertificate_State": (
        ("STATE_UNSPECIFIED", 0),
        ("PROVISIONING", 1),
        ("FAILED", 2),
        ("ACTIVE", 3),
    ),
    "Certificate_ManagedCertificate_ProvisioningIssue_Reason": (
        ("REASON_UNSPECIFIED", 0),
        ("AUTHORIZATION_ISSUE", 1),
        ("RATE_LIMITED", 2),
    ),
    "Certificate_ManagedCertificate_AuthorizationAttemptInfo_State": (
        ("STATE_UNSPECIFIED", 0),
        ("AUTHORIZING", 1),
        ("AUTHORIZED", 6),
        ("FAILED", 7),
    ),
    "Certificate_ManagedCertificate_AuthorizationAttemptInfo_FailureReason": (
        ("FAILURE_REASON_UNSPECIFIED", 0),
        ("CONFIG", 1),
        ("CAA", 2),
        ("RATE_LIMITED", 3),
    ),
    "Certificate_ManagedCertificate_AuthorizationAttemptInfo_Troubleshooting_Issue": (
        ("ISSUE_UNSPECIFIED", 0),
        ("CNAME_MISMATCH", 1),
        ("RESOLVED_TO_NOT_SERVING", 2),
        ("RESOLVED_TO_SERVING_ON_ALT_PORTS", 3),
        ("NO_RESOLVED_IPS", 4),
        ("CERTIFICATE_NOT_ATTACHED", 5),
    ),
    "CertificateMapEntry_Matcher": (
        ("MATCHER_UNSPECIFIED", 0),
        ("PRIMARY", 1),
    ),
    "ServingState": (
        ("SERVING_STATE_UNSPECIFIED", 0),
        ("ACTIVE", 1),
        ("PENDING", 2),
    ),
    "DnsAuthorization_Type": (
        ("TYPE_UNSPECIFIED", 0),
        ("FIXED_RECORD", 1),
        ("PER_PROJECT_RECORD", 2),
    ),
    "CertificateIssuanceConfig_KeyAlgorithm": (
        ("KEY_ALGORITHM_UNSPECIFIED", 0),
        ("RSA_2048", 1),
        ("ECDSA_P256", 4),
    ),
}

# The package of each service, and its tables.
TABLES: Final = {
    "google.cloud.apigateway.v1": (GATEWAY_MESSAGES, GATEWAY_ENUMS),
    "google.cloud.certificatemanager.v1": (CERTMANAGER_MESSAGES, CERTMANAGER_ENUMS),
}

# Each resource: its service, its name, the plural in its List method, and its REST collection.
_GATEWAY = "google.cloud.apigateway.v1.ApiGatewayService"
_CERTS = "google.cloud.certificatemanager.v1.CertificateManager"
RESOURCES: Final = (
    (_GATEWAY, "Gateway", "Gateways", "gateways"),
    (_GATEWAY, "Api", "Apis", "apis"),
    (_GATEWAY, "ApiConfig", "ApiConfigs", "configs"),
    (_CERTS, "Certificate", "Certificates", "certificates"),
    (_CERTS, "CertificateMap", "CertificateMaps", "certificateMaps"),
    (_CERTS, "CertificateMapEntry", "CertificateMapEntries", "certificateMapEntries"),
    (_CERTS, "DnsAuthorization", "DnsAuthorizations", "dnsAuthorizations"),
    (
        _CERTS,
        "CertificateIssuanceConfig",
        "CertificateIssuanceConfigs",
        "certificateIssuanceConfigs",
    ),
    (_CERTS, "TrustConfig", "TrustConfigs", "trustConfigs"),
)


def _forms() -> dict[str, tuple[str, str, str, str]]:
    """For each gRPC path: the REST method, the request field that holds the name in the address
    (empty when the resource's own name is used), the field that is the body, and what follows the
    name in the address."""
    out: dict[str, tuple[str, str, str, str]] = {}
    for service, resource, plural, collection in RESOURCES:
        field = resource[0].lower() + resource[1:]  # the JSON name of the request's resource field
        out[f"/{service}/List{plural}"] = ("GET", "parent", "", f"/{collection}")
        out[f"/{service}/Get{resource}"] = ("GET", "name", "", "")
        out[f"/{service}/Create{resource}"] = ("POST", "parent", field, f"/{collection}")
        out[f"/{service}/Update{resource}"] = ("PATCH", "", field, "")
        out[f"/{service}/Delete{resource}"] = ("DELETE", "name", "", "")
    return out


FORMS: Final = _forms()


def form(path: str, body: Mapping[str, Any]) -> tuple[str, str, str, dict[str, Any]]:
    """The REST (method, path, query, body) of a gRPC call. Each request field that is neither in
    the address nor the body, such as an id, an update mask or a page size, is a query value."""
    verb, key, resource, suffix = FORMS[path]
    payload = dict(body.get(resource, {}))
    name = str(body.get(key, "") if key else payload.get("name", ""))
    query = urlencode({item: value for item, value in body.items() if item not in (key, resource)})
    return verb, f"/v1/{quote(name, safe='/')}{suffix}", query, payload


@cache
def classes() -> dict[str, dict[str, type[Message]]]:
    """The message classes of each package, by their table names, built once."""
    return {
        package: build(package, f"{package.replace('.', '/')}/serve_table.proto", table, enums)
        for package, (table, enums) in TABLES.items()
    }


# The resource that a collection of an operation's target holds, and its package.
TARGETS: Final = {
    collection: (service.rpartition(".")[0], resource)
    for service, resource, _, collection in RESOURCES
}


def packed_of(reply: Mapping[str, Any]) -> dict[str, type[Message]]:
    """The class of each Any field of a long-running Operation's JSON reply, by field name. The
    REST replies carry no "@type", so the target's collection says what they hold. Any other
    reply, and an unknown collection, give nothing; an empty response gives no "response"."""
    metadata = reply.get("metadata")
    target = str(metadata.get("target", "")) if isinstance(metadata, Mapping) else ""
    found = TARGETS.get(target.split("/")[-2:][0])
    if found is None:
        return {}
    package, resource = found
    table = classes()[package]
    packed = {"metadata": table["OperationMetadata"]}
    if reply.get("response"):
        packed["response"] = table[resource]
    return packed


def _unary(
    method: calls.Method, invoke: calls.Invoke
) -> Callable[[Message, grpc.aio.ServicerContext], Awaitable[Message]]:
    """One method. It is not calls.py's handler because an Operation holds Any fields, which only
    `rest.message_of` packs."""
    deletes = method.path.rsplit("/", 1)[1].startswith("Delete")

    async def call(request: Message, context: grpc.aio.ServicerContext) -> Message:
        metadata = {
            key.lower(): value
            for key, value in context.invocation_metadata() or ()
            if isinstance(value, str)
        }
        try:
            reply = await invoke(method.path, metadata, json_format.MessageToDict(request))
        except Refused as refused:
            # abort never returns: it ends the call by raising.
            await context.abort(calls.status_of(refused), refused.message)
        packed = packed_of(reply)
        if deletes:
            # The .proto gives a Delete's operation the response Empty, and the official client
            # fails on a done operation that has neither a response nor an error.
            packed["response"] = empty_pb2.Empty
        return rest.message_of(reply, method.response, packed)

    return call


def _handler(
    service: str, name: str, request: str, response: str, invoke: calls.Invoke
) -> grpc.RpcMethodHandler:
    table = classes()[service.rpartition(".")[0]]
    method = calls.Method(
        f"/{service}/{name}", table[request], table["Operation" if response == LRO else response]
    )
    return grpc.unary_unary_rpc_method_handler(
        _unary(method, invoke),
        request_deserializer=method.request.FromString,
        response_serializer=method.response.SerializeToString,
    )


def grpc_handlers(
    sessions: async_sessionmaker[AsyncSession], settings: Settings
) -> list[grpc.GenericRpcHandler]:
    """The handlers of the two services, for the gRPC server."""
    invoke = rest.invoke(
        sessions, settings, form, google.answer, store=google.STORE, internal=google.INTERNAL
    )
    return [
        grpc.method_handlers_generic_handler(
            service,
            {
                name: _handler(service, name, request, response, invoke)
                for name, request, response in methods
            },
        )
        for service, (_, methods) in SERVICES.items()
    ]
