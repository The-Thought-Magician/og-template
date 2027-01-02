"""The claims of the cloud services, against one sample request of each cloud of each service.

The services are asked in their listed order, and the first one that claims a request answers it
unless it gives None. So each sample must be claimed first by its own service; a later claimant
may share the path, and the listed overlaps are checked in order. A queue call (the SQS server's
own) is claimed by none. The claims are plain functions, so nothing here starts a server or a
database. The samples are made up; they are shaped as each cloud's client sends them.
"""

from typing import Any, cast

import pytest

from app.cloud.mailai import Options as MailaiOptions
from app.cloud.server import Service, Signals, services

SES = "AWS4-HMAC-SHA256 Credential=AKIAEXAMPLE/20270101/us-east-1/ses/aws4_request, Signature=0"
BEDROCK = "AWS4-HMAC-SHA256 Credential=AKIAEXAMPLE/20270101/us-east-1/bedrock/aws4_request, S=0"
SNS = "AWS4-HMAC-SHA256 Credential=AKIAEXAMPLE/20270101/us-east-1/sns/aws4_request, Signature=0"
SECRETS = (
    "AWS4-HMAC-SHA256 Credential=AKIAEXAMPLE/20270101/us-east-1/secretsmanager/aws4_request, S=0"
)
RDS = "AWS4-HMAC-SHA256 Credential=AKIAEXAMPLE/20270101/us-east-1/rds/aws4_request, Signature=0"
COGNITO_IDP = (
    "AWS4-HMAC-SHA256 Credential=AKIAEXAMPLE/20270101/us-east-1/cognito-idp/aws4_request, S=0"
)
COGNITO_ID = (
    "AWS4-HMAC-SHA256 Credential=AKIAEXAMPLE/20270101/us-east-1/cognito-identity/aws4_request, S=0"
)
CACHE = "AWS4-HMAC-SHA256 Credential=AKIAEXAMPLE/20270101/us-east-1/elasticache/aws4_request, S=0"
LOGS = "AWS4-HMAC-SHA256 Credential=AKIAEXAMPLE/20270101/us-east-1/logs/aws4_request, Signature=0"
SQS = "AWS4-HMAC-SHA256 Credential=AKIAEXAMPLE/20270101/us-east-1/sqs/aws4_request, Signature=0"
ORACLE = (
    'Signature version="1",headers="date (request-target) host",keyId="k",algorithm="rsa-sha256"'
)
LAMBDA = (
    "AWS4-HMAC-SHA256 Credential=AKIAEXAMPLE/20270101/us-east-1/lambda/aws4_request, Signature=0"
)
ECS = "AWS4-HMAC-SHA256 Credential=AKIAEXAMPLE/20270101/us-east-1/ecs/aws4_request, Signature=0"
ACM = "AWS4-HMAC-SHA256 Credential=AKIAEXAMPLE/20270101/us-east-1/acm/aws4_request, Signature=0"
ROUTE53 = (
    "AWS4-HMAC-SHA256 Credential=AKIAEXAMPLE/20270101/us-east-1/route53/aws4_request, Signature=0"
)
APIGATEWAY = (
    "AWS4-HMAC-SHA256 Credential=AKIAEXAMPLE/20270101/us-east-1/apigateway/aws4_request,"
    " Signature=0"
)
ELB = (
    "AWS4-HMAC-SHA256 Credential=AKIAEXAMPLE/20270101/us-east-1/elasticloadbalancing/aws4_request,"
    " Signature=0"
)
EC2 = "AWS4-HMAC-SHA256 Credential=AKIAEXAMPLE/20270101/us-east-1/ec2/aws4_request, Signature=0"
BEARER = {"authorization": "Bearer token"}
COSMOS_HEADERS = {
    "authorization": "type%3Dmaster%26ver%3D1.0%26sig%3Dabc",
    "x-ms-date": "Mon, 01 Jan 2027 00:00:00 GMT",
}

# (the service that owns the sample, the raw path, the query, the headers)
SAMPLES: list[tuple[str, str, str, dict[str, str]]] = [
    # mailai: Amazon SES and Bedrock, Google Vertex AI, Azure mail and OpenAI, Oracle mail and AI
    ("mailai", "/v2/email/outbound-emails", "", {"authorization": SES}),
    ("mailai", "/model/anthropic.claude/converse", "", {"authorization": BEDROCK}),
    (
        "mailai",
        "/v1/projects/p/locations/us-central1/publishers/google/models/gemini:generateContent",
        "",
        {},
    ),
    ("mailai", "/emails:send", "api-version=2025-09-01", {"authorization": "HMAC-SHA256 x"}),
    ("mailai", "/openai/deployments/d/chat/completions", "api-version=2024", {"api-key": "k"}),
    ("mailai", "/20220926/actions/submitEmail", "", {"authorization": ORACLE}),
    ("mailai", "/20231130/actions/chat", "", {"authorization": ORACLE}),
    # network: API Gateway, Route 53, Elastic Load Balancing and ACM (Amazon), Cloud DNS (Google),
    # Azure's DNS zones and API Management, and Oracle's gateways and load balancers
    ("network", "/restapis/abc123/stages", "", {"authorization": APIGATEWAY}),
    ("network", "/2013-04-01/hostedzone", "", {"authorization": ROUTE53}),
    ("network", "/", "Action=DescribeLoadBalancers&Version=2015-12-01", {"authorization": ELB}),
    (
        "network",
        "/",
        "",
        {"x-amz-target": "CertificateManager.ListCertificates", "authorization": ACM},
    ),
    ("network", "/dns/v1/projects/p/managedZones", "", BEARER),
    (
        "network",
        "/subscriptions/s/resourceGroups/rg/providers/Microsoft.Network/dnsZones/z",
        "api-version=2018-05-01",
        BEARER,
    ),
    (
        "network",
        "/subscriptions/s/resourceGroups/rg/providers/Microsoft.ApiManagement/service/svc/apis/a",
        "api-version=2022-08-01",
        BEARER,
    ),
    ("network", "/20190501/gateways", "", {"authorization": ORACLE}),
    ("network", "/20170115/loadBalancers", "", {"authorization": ORACLE}),
    # topics: Amazon SNS, Google Pub/Sub and Cloud Tasks, Azure Queue Storage, Oracle queues
    ("topics", "/", "Action=Publish", {"authorization": SNS}),
    ("topics", "/v1/projects/p/topics/t", "", BEARER),
    ("topics", "/v2/projects/p/locations/us-east1/queues", "", BEARER),
    (
        "topics",
        "/myqueue/messages",
        "",
        {"authorization": "SharedKey acc:sig", "x-ms-version": "1"},
    ),
    ("topics", "/myqueue/messages", "sig=abc&sv=2020", {}),
    ("topics", "/20210201/queues", "", {"authorization": ORACLE}),
    ("topics", "/20181201/topics", "", {"authorization": ORACLE}),
    # monitor: CloudWatch Logs, Cloud Logging and Monitoring, Azure Monitor, Oracle logs
    (
        "monitor",
        "/",
        "",
        {"x-amz-target": "Logs_20140328.DescribeLogGroups", "authorization": LOGS},
    ),
    ("monitor", "/v2/entries:list", "", BEARER),
    ("monitor", "/v1/workspaces/ws-1/query", "", BEARER),
    ("monitor", "/20200831/logGroups", "", {"authorization": ORACLE}),
    # secrets: Secrets Manager, Secret Manager, Key Vault, Oracle Vault
    (
        "secrets",
        "/",
        "",
        {"x-amz-target": "secretsmanager.GetSecretValue", "authorization": SECRETS},
    ),
    ("secrets", "/v1/projects/p/secrets", "", BEARER),
    ("secrets", "/google/token", "", {}),
    ("secrets", "/secrets/my-secret/abc123", "api-version=7.4", BEARER),
    ("secrets", "/20180608/vaults", "", {"authorization": ORACLE}),
    # data: DynamoDB, Firestore (Bigtable is gRPC only), Table Storage, Cosmos DB, Oracle NoSQL
    ("data", "/", "", {"x-amz-target": "DynamoDB_20120810.PutItem"}),
    ("data", "/v1/projects/p/databases/(default)/documents/c/d", "", {}),
    ("data", "/acct/Tables", "restype=x", {"dataserviceversion": "3.0"}),
    (
        "data",
        "/acct/Tables('people')",
        "",
        {"x-ms-version": "2019-02-02", "authorization": "SharedKey acct:sig"},
    ),
    ("data", "/", "", COSMOS_HEADERS),
    ("data", "/20190828/tables", "", {"authorization": ORACLE}),
    # identity: Cognito, Identity Platform, Entra (Graph and sign-in) and Oracle IAM
    ("identity", "/", "", {"x-amz-target": "AWSCognitoIdentityProviderService.CreateUserPool"}),
    ("identity", "/", "", {"x-amz-target": "AWSCognitoIdentityService.GetId"}),
    ("identity", "/us-east-1_abc123/.well-known/jwks.json", "", {}),
    ("identity", "/v1/accounts:signUp", "key=AIzaExample", {}),
    ("identity", "/v1.0/users", "", BEARER),
    ("identity", "/tenant-id/oauth2/v2.0/authorize", "client_id=c&response_type=code", {}),
    ("identity", "/20160918/users", "", {"authorization": ORACLE}),
    ("identity", "/20160918/policies", "", {"authorization": ORACLE}),
    # sql: RDS and ElastiCache, Cloud SQL, Azure Database and Cache, Oracle Autonomous DB and OCI
    # Cache
    ("sql", "/", "", {"authorization": RDS}),
    ("sql", "/", "", {"authorization": CACHE}),
    ("sql", "/sql/v1beta4/projects/p/instances", "", BEARER),
    (
        "sql",
        "/subscriptions/s/resourceGroups/g/providers/Microsoft.DBforPostgreSQL/flexibleServers/x",
        "api-version=2023-03-01-preview",
        BEARER,
    ),
    # The same version date as Oracle IAM's: the resource name tells them apart.
    ("sql", "/20160918/autonomousDatabases", "", {"authorization": ORACLE}),
    ("sql", "/20220315/redisClusters", "", {"authorization": ORACLE}),
]

# compute: Lambda, EC2 and ECS, Cloud Run, Cloud Functions, Cloud Build, Compute Engine, Oracle's
# functions, DevOps and machines, and Azure's functions and registries. Each sample is answered by
# compute.
COMPUTE: list[tuple[str, str, dict[str, str]]] = [
    ("/2015-03-31/functions/fn/invocations", "", {"authorization": LAMBDA}),
    ("/lambda-url/abc123/", "", {}),
    ("/", "Action=DescribeInstances&Version=2016-11-15", {"authorization": EC2}),
    (
        "/",
        "",
        {"x-amz-target": "AmazonEC2ContainerServiceV20141113.ListClusters", "authorization": ECS},
    ),
    ("/v1/projects/p/builds", "", BEARER),
    ("/v1/projects/p/locations/us-central1/operations/build-" + "0" * 32, "", BEARER),
    ("/v1/projects/p/locations/us-central1/functions/fn", "", BEARER),
    ("/compute/v1/projects/p/zones/us-central1-a/instances", "", BEARER),
    ("/compute/v1/projects/p/zones/us-central1-a/operations/op-1", "", BEARER),
    ("/google/functions/uploads/" + "0" * 32, "", BEARER),
    ("/google/functions/gen1/p/us-central1/fn", "", {}),
    ("/20260325/functions", "", {"authorization": ORACLE}),
    ("/20210630/projects/p/buildPipelines", "", {"authorization": ORACLE}),
    ("/20160918/instances", "", {"authorization": ORACLE}),
    (
        "/subscriptions/s/resourceGroups/rg/providers/Microsoft.Web/sites/app",
        "api-version=2023-01-01",
        BEARER,
    ),
    (
        "/subscriptions/s/resourceGroups/rg/providers/Microsoft.ContainerRegistry/registries/r",
        "api-version=2023-07-01",
        BEARER,
    ),
]
# Cloud Run and Cloud Functions under /v2: compute answers them before Cloud Tasks, the topics part.
COMPUTE_FIRST: list[tuple[str, str, dict[str, str]]] = [
    ("/v2/projects/p/locations/us-central1/services", "", BEARER),
    ("/v2/projects/p/locations/us-central1/functions/fn", "", BEARER),
]
SAMPLES += [("compute", raw_path, query, headers) for raw_path, query, headers in COMPUTE]

# Google's load balancer calls share Compute Engine's prefix, which the compute part claims as well.
# The network part is asked first, so it answers its own calls, and the compute part may answer.
NETWORK_FIRST_COMPUTE: list[tuple[str, str, dict[str, str]]] = [
    ("/compute/v1/projects/p/global/urlMaps/um", "", BEARER),
]
# Google's gateway, certificate and network operation addresses are Secret Manager's broad prefix
# too: the network part answers them first.
NETWORK_FIRST_SECRETS: list[tuple[str, str, dict[str, str]]] = [
    ("/v1/projects/p/locations/global/certificateMaps/cm", "", BEARER),
    ("/v1/projects/p/locations/global/operations/net-" + "0" * 32, "", BEARER),
]

# Shared paths: Memorystore and Secret Manager both claim them, the SQL part first. Its answer is
# None for a call that is not Memorystore's (a key with no SQL prefix, a locations path), and then
# the secrets answer it. A Memorystore instance or operation is always Memorystore's own call.
OPERATION = "/v1/projects/p/locations/us-central1/operations/operation-" + "0" * 32
SHARED: list[tuple[str, str, dict[str, str]]] = [
    ("/v1/projects/p/locations", "", BEARER),
    ("/v1/projects/p/locations/us-central1", "", BEARER),
    ("/v1/projects/p/locations/us-central1/operations", "", BEARER),
    ("/v1/projects/p/locations/us-central1/instances", "", BEARER),
    (OPERATION, "", BEARER),
]

# Entra's token address is claimed by identity, which answers it and hands the Key Vault grants to
# the secrets' rules; identity's Identity Platform admin path is also the secrets' broad prefix.
# Identity answers first in both, so the listed claimants are identity then secrets.
IDENTITY_FIRST: list[tuple[str, str, dict[str, str]]] = [
    ("/tenant-id/oauth2/v2.0/token", "", {}),
    ("/v1/projects/p/accounts", "", BEARER),
]

# Queue calls are the queue server's own: no service claims them.
QUEUE_CALLS: list[tuple[str, str, dict[str, str]]] = [
    ("/", "", {"x-amz-target": "AmazonSQS.ListQueues", "authorization": SQS}),
    ("/", "Action=SendMessage&QueueUrl=q", {"authorization": SQS}),
    ("/", "Action=ListQueues", {}),
]


def _listed() -> tuple[Service, ...]:
    # The claims need no dependency, so the serving parts are not built here.
    nothing = cast(Any, None)
    options = cast(MailaiOptions, nothing)
    return services(nothing, nothing, Signals(), options)


def claimed_by(raw_path: str, query: str, headers: dict[str, str]) -> list[str]:
    return [service.name for service in _listed() if service.claims(raw_path, query, headers)]


@pytest.mark.parametrize(("owner", "raw_path", "query", "headers"), SAMPLES)
def test_one_service_claims_each_sample(
    owner: str, raw_path: str, query: str, headers: dict[str, str]
) -> None:
    assert claimed_by(raw_path, query, headers)[:1] == [owner]


@pytest.mark.parametrize(("raw_path", "query", "headers"), SHARED)
def test_shared_paths_are_claimed_by_sql_then_secrets(
    raw_path: str, query: str, headers: dict[str, str]
) -> None:
    assert claimed_by(raw_path, query, headers)[:1] == ["sql"]


@pytest.mark.parametrize(("raw_path", "query", "headers"), COMPUTE_FIRST)
def test_compute_answers_first_then_topics_may_answer(
    raw_path: str, query: str, headers: dict[str, str]
) -> None:
    assert claimed_by(raw_path, query, headers)[:1] == ["compute"]


@pytest.mark.parametrize(("raw_path", "query", "headers"), NETWORK_FIRST_COMPUTE)
def test_network_answers_first_then_compute_may_answer(
    raw_path: str, query: str, headers: dict[str, str]
) -> None:
    assert claimed_by(raw_path, query, headers)[:1] == ["network"]


@pytest.mark.parametrize(("raw_path", "query", "headers"), NETWORK_FIRST_SECRETS)
def test_network_answers_first_then_secrets_may_answer(
    raw_path: str, query: str, headers: dict[str, str]
) -> None:
    assert claimed_by(raw_path, query, headers)[:1] == ["network"]


@pytest.mark.parametrize(("raw_path", "query", "headers"), IDENTITY_FIRST)
def test_identity_answers_first_then_secrets_may_answer(
    raw_path: str, query: str, headers: dict[str, str]
) -> None:
    assert claimed_by(raw_path, query, headers)[:1] == ["identity"]


@pytest.mark.parametrize(("raw_path", "query", "headers"), QUEUE_CALLS)
def test_no_service_claims_a_queue_call(raw_path: str, query: str, headers: dict[str, str]) -> None:
    assert claimed_by(raw_path, query, headers) == []


def test_every_service_has_samples_for_its_clouds() -> None:
    owners = [owner for owner, *_ in SAMPLES]
    counts = {service.name: owners.count(service.name) for service in _listed()}
    assert counts == {
        "mailai": 7,
        "network": 9,
        "monitor": 4,
        "compute": 16,
        "topics": 7,
        "data": 6,
        "sql": 6,
        "identity": 8,
        "secrets": 5,
    }


def test_service_names_are_unique() -> None:
    names = [service.name for service in _listed()]
    assert len(names) == len(set(names))
