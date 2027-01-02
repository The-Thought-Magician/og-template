# The cloud's client is not in the project, so its imports are not checked.
# pyright: reportMissingImports=false, reportMissingModuleSource=false
# The SDK is not installed here, so its objects have no type.
# pyright: reportAttributeAccessIssue=false, reportIndexIssue=false
"""Runs the official Google Cloud Logging and Cloud Monitoring clients against a running server.

The server is started with scripts/cloud_try.sh, which prints the JSON address, the gRPC address and
a bearer token for a key whose monitor prefix is the project below. Set CLOUD_LIVE_URL (the JSON
address, for example http://127.0.0.1:8000), CLOUD_LIVE_GRPC (for example 127.0.0.1:50051) and
CLOUD_LIVE_TOKEN (the bearer token). Nothing here calls a real cloud: the address is ours. Not run
yet: this file is for the check at the end of the list."""

import os
import uuid
from collections.abc import Callable
from datetime import UTC, datetime, timedelta

import grpc
from google.api import metric_pb2
from google.cloud import logging_v2, monitoring_v3
from google.oauth2.credentials import Credentials

URL = os.environ["CLOUD_LIVE_URL"]
GRPC_HOST = os.environ["CLOUD_LIVE_GRPC"]
TOKEN = os.environ["CLOUD_LIVE_TOKEN"]
PROJECT = "live-" + uuid.uuid4().hex[:8]


class _Bearer(grpc.UnaryUnaryClientInterceptor):
    """Adds the bearer token to each gRPC call, as the server reads it from the metadata."""

    def intercept_unary_unary(  # pyright: ignore[reportIncompatibleMethodOverride]  # grpc names them alike
        self,
        continuation: Callable[[grpc.ClientCallDetails, object], object],
        client_call_details: grpc.ClientCallDetails,
        request: object,
    ) -> object:
        details = client_call_details
        metadata = list(details.metadata or []) + [("authorization", f"Bearer {TOKEN}")]
        moved = _Details(
            details.method,
            details.timeout,
            metadata,
            details.credentials,
            details.wait_for_ready,
            details.compression,
        )
        return continuation(moved, request)


class _Details(grpc.ClientCallDetails):
    def __init__(
        self,
        method: str,
        timeout: float | None,
        metadata: list[tuple[str, str | bytes]],
        credentials: object,
        wait_for_ready: bool | None,
        compression: object,
    ) -> None:
        self.method = method
        self.timeout = timeout
        self.metadata = metadata
        self.credentials = credentials
        self.wait_for_ready = wait_for_ready
        self.compression = compression


def logging_client() -> logging_v2.Client:
    return logging_v2.Client(
        project=PROJECT,
        credentials=Credentials(TOKEN),
        client_options={"api_endpoint": URL},
        _use_grpc=False,
    )


def check_logs() -> None:
    client = logging_client()
    logger = client.logger("live-app")
    logger.log_text("disk error", severity="ERROR")
    logger.log_struct({"level": "info", "message": "started"}, severity="INFO")
    found = list(
        client.list_entries(
            filter_=f'logName="projects/{PROJECT}/logs/live-app" AND severity>="ERROR"'
        )
    )
    assert [entry.payload for entry in found] == ["disk error"], found
    print("logs: written and read back")


def check_sinks() -> None:
    client = logging_client()
    sink = client.sink(
        "live-audit",
        filter_='severity>="WARNING"',
        destination="storage.googleapis.com/live-bucket",
    )
    sink.create()
    names = [item.name for item in client.list_sinks()]
    assert f"projects/{PROJECT}/sinks/live-audit" in names, names
    print("sinks: made and listed")


def check_series() -> None:
    channel = grpc.intercept_channel(grpc.insecure_channel(GRPC_HOST), _Bearer())
    transport = monitoring_v3.services.metric_service.transports.MetricServiceGrpcTransport(
        channel=channel
    )
    client = monitoring_v3.MetricServiceClient(transport=transport)
    now = datetime.now(UTC)
    series = monitoring_v3.TimeSeries()
    series.metric.type = "custom.googleapis.com/live/jobs"
    series.resource.type = "global"
    series.resource.labels["project_id"] = PROJECT
    series.metric_kind = metric_pb2.MetricDescriptor.MetricKind.GAUGE
    series.value_type = metric_pb2.MetricDescriptor.ValueType.DOUBLE
    point = monitoring_v3.Point()
    point.interval.end_time = now
    point.value.double_value = 5.0
    series.points = [point]
    client.create_time_series(name=f"projects/{PROJECT}", time_series=[series])
    found = client.list_time_series(
        request={
            "name": f"projects/{PROJECT}",
            "filter": 'metric.type = "custom.googleapis.com/live/jobs"',
            "interval": {
                "start_time": now - timedelta(hours=1),
                "end_time": now + timedelta(minutes=1),
            },
            "view": monitoring_v3.ListTimeSeriesRequest.TimeSeriesView.FULL,
        }
    )
    assert len(list(found)) == 1
    print("series: written and read back")


if __name__ == "__main__":
    check_logs()
    check_sinks()
    check_series()
