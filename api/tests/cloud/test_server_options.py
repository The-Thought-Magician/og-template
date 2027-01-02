"""OPTIONS on the door: no cloud call runs for it. A service either answers it as its cloud does or
refuses it with its own 405, and a signed queue or scheduler call sent with OPTIONS never runs."""

import pytest

from .conftest import Aws, Refused
from .test_services_claims import QUEUE_CALLS, SAMPLES

# The switches that turn each service on, so every sample reaches its own service.
SWITCHES = """AUTOMATIONS_ENABLED AZURE_COSMOS_ENABLED AZURE_PIPELINES_ENABLED AZURE_TABLES_ENABLED
BUILDS_ENABLED CLOUD_AZURE_CONTAINERS CLOUD_AZURE_FUNCTIONS CLOUD_AZURE_REGISTRY
CLOUD_AZURE_REGISTRY_RUNS CLOUD_AZURE_VMS CLOUD_IDENTITY_ORACLE_ENABLED
CLOUD_MAILAI_AZURE_AI_ENABLED CLOUD_MAILAI_GOOGLE_ENABLED CLOUD_MAILAI_ORACLE_AI_ENABLED
CLOUD_MAILAI_ORACLE_SEND_ENABLED CLOUD_RUN_CONTAINERS CLOUD_SQL_ENABLED DYNAMO_ENABLED
GOOGLE_CONTAINERS_ENABLED GOOGLE_DATA_ENABLED GOOGLE_FUNCTIONS_ENABLED
GOOGLE_NETWORK_BALANCERS_ENABLED GOOGLE_NETWORK_CERTIFICATES_ENABLED GOOGLE_NETWORK_DNS_ENABLED
GOOGLE_NETWORK_GATEWAYS_ENABLED GOOGLE_VMS_ENABLED IDENTITY_AZURE_ENABLED IDENTITY_ENABLED
IDENTITY_GOOGLE_ENABLED NETWORK_BALANCERS_ENABLED NETWORK_CERTIFICATES_ENABLED
NETWORK_DNS_ENABLED NETWORK_GATEWAYS_ENABLED ORACLE_CONTAINERS_ENABLED ORACLE_DEVOPS_ENABLED
ORACLE_FUNCTIONS_ENABLED ORACLE_NETWORK_BALANCERS_ENABLED ORACLE_NETWORK_CERTIFICATES_ENABLED
ORACLE_NETWORK_DNS_ENABLED ORACLE_NETWORK_GATEWAYS_ENABLED ORACLE_NOSQL_ENABLED
ORACLE_REGISTRY_ENABLED ORACLE_SQL_ENABLED ORACLE_VMS_ENABLED SQL_AZURE_ENABLED
FUNCTIONS_ENABLED TABLES_ENABLED REGISTRY_ENABLED""".split()

EVERY_CALL = [*SAMPLES, *(("queue", *call) for call in QUEUE_CALLS)]


@pytest.fixture
def switched_on(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in SWITCHES:
        monkeypatch.setenv(name, "true")


@pytest.mark.parametrize(("owner", "raw_path", "query", "headers"), EVERY_CALL)
async def test_no_service_answers_options_with_success(
    aws: Aws,
    switched_on: None,
    owner: str,
    raw_path: str,
    query: str,
    headers: dict[str, str],
) -> None:
    """Every sample, sent with OPTIONS, is refused by its own service (an error status), never
    answered as if it were a GET or a POST."""
    url = f"{raw_path}?{query}" if query else raw_path
    response = await aws.http.request("OPTIONS", url, headers=headers)
    assert response.status_code >= 400, owner


@pytest.mark.parametrize(
    ("path", "headers", "service"),
    [
        ("/?Action=ListQueues", {}, "sqs"),
        (
            "/",
            {"content-type": "application/x-amz-json-1.0", "x-amz-target": "AmazonSQS.ListQueues"},
            "sqs",
        ),
        ("/schedules", {}, "scheduler"),
    ],
)
async def test_a_signed_queue_or_scheduler_call_sent_with_options_is_a_405(
    aws: Aws, path: str, headers: dict[str, str], service: str
) -> None:
    """The three protocols of the queue and scheduler doors each refuse OPTIONS with a 405 in
    their own error shape, even when the signature is right."""
    response = await aws.send("OPTIONS", path, b"", headers, service)
    assert response.status_code == 405
    assert "MethodNotAllowed" in response.text or (
        response.headers.get("x-amzn-errortype") == "MethodNotAllowed"
    )


async def test_options_with_a_create_queue_query_makes_no_queue(aws: Aws) -> None:
    """The query of an OPTIONS call is not read as an action: no queue is made by it."""
    response = await aws.send(
        "OPTIONS", "/?Action=CreateQueue&QueueName=made-by-options", b"", {}, "sqs"
    )
    assert response.status_code == 405
    with pytest.raises(Refused):
        await aws.sqs("GetQueueUrl", QueueName="made-by-options")
