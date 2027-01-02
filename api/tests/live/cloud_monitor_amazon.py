# The cloud's client is not in the project, so its imports are not checked.
# pyright: reportMissingImports=false, reportMissingModuleSource=false
# The SDK is not installed here, so its objects have no type.
# pyright: reportAttributeAccessIssue=false, reportIndexIssue=false
"""Runs the official AWS SDK for Python (boto3) CloudWatch Logs and CloudWatch clients against a
running server.

The server is started with scripts/cloud_try.sh, which prints the address and a key whose monitor
prefix is the name prefix below. Set CLOUD_LIVE_URL (for example http://127.0.0.1:8000),
CLOUD_LIVE_KEY and CLOUD_LIVE_SECRET (the key pair), and CLOUD_LIVE_REGION. Nothing here calls a
real cloud: the address is ours. Not run yet: this file is for the check at the end of the list."""

import os
import uuid
from datetime import UTC, datetime, timedelta

import boto3

URL = os.environ["CLOUD_LIVE_URL"]
REGION = os.environ.get("CLOUD_LIVE_REGION", "us-east-1")
PREFIX = "live-" + uuid.uuid4().hex[:8]


def _client(service: str) -> object:
    return boto3.client(
        service,
        endpoint_url=URL,
        aws_access_key_id=os.environ["CLOUD_LIVE_KEY"],
        aws_secret_access_key=os.environ["CLOUD_LIVE_SECRET"],
        region_name=REGION,
    )


def main() -> None:
    logs = _client("logs")
    metrics = _client("cloudwatch")
    group = f"{PREFIX}-app"
    stream = "s1"
    now = datetime.now(UTC)

    logs.create_log_group(logGroupName=group)
    logs.create_log_stream(logGroupName=group, logStreamName=stream)
    logs.put_log_events(
        logGroupName=group,
        logStreamName=stream,
        logEvents=[
            {"timestamp": int(now.timestamp() * 1000), "message": '{"status": 500}'},
            {"timestamp": int(now.timestamp() * 1000) + 1, "message": '{"status": 200}'},
        ],
    )
    found = logs.filter_log_events(logGroupName=group, filterPattern="{ $.status = 500 }")
    assert [event["message"] for event in found["events"]] == ['{"status": 500}'], found

    query = logs.start_query(
        logGroupName=group,
        startTime=int((now - timedelta(hours=1)).timestamp()),
        endTime=int((now + timedelta(hours=1)).timestamp()),
        queryString="filter status = 500 | stats count(*) as n",
    )
    result = logs.get_query_results(queryId=query["queryId"])
    assert result["status"] == "Complete", result

    metrics.put_metric_data(
        Namespace=f"{PREFIX}/App",
        MetricData=[
            {"MetricName": "Errors", "Value": 2.0, "Timestamp": now - timedelta(seconds=30)}
        ],
    )
    stats = metrics.get_metric_statistics(
        Namespace=f"{PREFIX}/App",
        MetricName="Errors",
        StartTime=now - timedelta(minutes=10),
        EndTime=now,
        Period=60,
        Statistics=["Sum"],
    )
    assert sum(point["Sum"] for point in stats["Datapoints"]) == 2.0, stats

    metrics.put_metric_alarm(
        AlarmName=f"{PREFIX}-too-many",
        MetricName="Errors",
        Namespace=f"{PREFIX}/App",
        Statistic="Sum",
        Period=60,
        EvaluationPeriods=1,
        Threshold=1.0,
        ComparisonOperator="GreaterThanThreshold",
    )
    alarms = metrics.describe_alarms(AlarmNames=[f"{PREFIX}-too-many"])
    assert len(alarms["MetricAlarms"]) == 1, alarms

    logs.delete_log_group(logGroupName=group)
    metrics.delete_alarms(AlarmNames=[f"{PREFIX}-too-many"])
    print("amazon monitor: every call answered")


if __name__ == "__main__":
    main()
