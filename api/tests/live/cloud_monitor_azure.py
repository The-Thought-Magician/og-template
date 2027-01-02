# The cloud's client is not in the project, so its imports are not checked.
# pyright: reportMissingImports=false, reportMissingModuleSource=false
"""Runs the official Azure SDK clients for Logs Ingestion, log queries and the metrics query against
a running server: azure-monitor-ingestion, azure-monitor-query and azure-monitor-querymetrics.

The server is started with scripts/cloud_try.sh, which prints its address and a key whose monitor
prefix covers the rule ID below. Set CLOUD_LIVE_URL to the address, with https, since the clients
send no token without TLS. Set AZURE_TENANT_ID, AZURE_CLIENT_ID and AZURE_CLIENT_SECRET as the key
command printed them. Nothing here calls a real cloud: the address is ours. Each client asks a token
for its own scope, and the credential gets it from our token address."""

import os
import uuid
from datetime import UTC, datetime, timedelta

import httpx
from azure.core.credentials import AccessToken
from azure.monitor.ingestion import LogsIngestionClient
from azure.monitor.query import LogsQueryClient
from azure.monitor.querymetrics import MetricsClient

URL = os.environ["CLOUD_LIVE_URL"]
RULE = "dcr-" + uuid.uuid4().hex
RESOURCE = (
    "/subscriptions/live/resourceGroups/live/providers/Microsoft.Compute/virtualMachines/vm-live"
)


class Bearer:
    """A credential that gets a token from our token address, for the scope the client asks."""

    def get_token(self, *scopes: str, **kwargs: object) -> AccessToken:
        answer = httpx.post(
            f"{URL}/{os.environ['AZURE_TENANT_ID']}/oauth2/v2.0/token",
            data={
                "grant_type": "client_credentials",
                "client_id": os.environ["AZURE_CLIENT_ID"],
                "client_secret": os.environ["AZURE_CLIENT_SECRET"],
                "scope": scopes[0],
            },
        )
        assert answer.status_code == 200, answer.text
        return AccessToken(answer.json()["access_token"], int(datetime.now(UTC).timestamp()) + 3600)


def ingest(now: datetime) -> None:
    client = LogsIngestionClient(
        endpoint=URL, credential=Bearer(), credential_scopes=["https://monitor.azure.com/.default"]
    )
    rows = [
        {"TimeGenerated": now.isoformat(), "Level": "error", "Count": 3},
        {"Level": "info", "Count": 1},
    ]
    client.upload(rule_id=RULE, stream_name="Custom-Live_CL", logs=rows)


def query(now: datetime) -> None:
    client = LogsQueryClient(
        credential=Bearer(), endpoint=URL, audience="https://api.loganalytics.io"
    )
    result = client.query_workspace(
        RULE, "Live_CL | where Level == 'error' | count", timespan=timedelta(hours=1)
    )
    assert result.tables[0].rows[0][0] == 1, result.tables


def push_and_read(now: datetime) -> None:
    body = {
        "time": now.isoformat(),
        "data": {
            "baseData": {
                "metric": "Jobs",
                "namespace": "Live",
                "dimNames": ["Queue"],
                "series": [{"dimValues": ["a"], "min": 1, "max": 4, "sum": 10, "count": 4}],
            }
        },
    }
    # The custom push has no Python client, so it is one plain POST, as the service documents it.
    sent = httpx.post(
        f"{URL}{RESOURCE}/metrics",
        json=body,
        headers={
            "Authorization": "Bearer "
            + Bearer().get_token("https://monitoring.azure.com/.default").token
        },
        timeout=30,
    )
    assert sent.status_code == 200, sent.text
    client = MetricsClient(endpoint=URL, credential=Bearer())
    client.query_resources(
        resource_ids=[RESOURCE],
        metric_namespace="Live",
        metric_names=["Jobs"],
        timespan=timedelta(hours=1),
        granularity=timedelta(minutes=1),
        aggregations=["Average"],
    )


if __name__ == "__main__":
    moment = datetime.now(UTC)
    ingest(moment)
    query(moment)
    push_and_read(moment)
    print("azure monitor live calls ran")
