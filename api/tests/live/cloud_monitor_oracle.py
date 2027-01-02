# The cloud's client is not in the project, so its imports are not checked.
# pyright: reportMissingImports=false, reportMissingModuleSource=false
"""Runs the official Oracle Python SDK (oci) for Logging, Log search and Monitoring against a
running
server: a log group and a log, a batch of entries and its search, a metric and its summary, and an
alarm that sends to one of our topics.

The server is started with scripts/cloud_try.sh, which prints the address and a key. Set
CLOUD_LIVE_URL (for example http://127.0.0.1:8000), CLOUD_LIVE_TENANCY, CLOUD_LIVE_USER,
CLOUD_LIVE_FINGERPRINT and CLOUD_LIVE_KEY_FILE (the private key in PEM). CLOUD_LIVE_TOPIC is an OCID
of one of our topics, and it is optional: without it the alarm check is skipped. Nothing here calls
a real cloud: the address is ours. The SDK takes one host per client, and Oracle's PostMetricData is
on another host, so this script makes a second client for it, on the same address."""

import os
import uuid
from datetime import UTC, datetime, timedelta

import oci

URL = os.environ["CLOUD_LIVE_URL"]
COMPARTMENT = os.environ.get("CLOUD_LIVE_COMPARTMENT", f"ocid1.compartment.oc1..{uuid.uuid4().hex}")
TOPIC = os.environ.get("CLOUD_LIVE_TOPIC", "")
RUN = uuid.uuid4().hex[:8]
FAILURES: list[str] = []


def _config() -> dict:
    with open(os.environ["CLOUD_LIVE_KEY_FILE"]) as handle:
        key = handle.read()
    return {
        "user": os.environ["CLOUD_LIVE_USER"],
        "fingerprint": os.environ["CLOUD_LIVE_FINGERPRINT"],
        "tenancy": os.environ["CLOUD_LIVE_TENANCY"],
        "key_content": key,
        "region": "eu-frankfurt-1",
    }


def _check(name: str, ok: bool) -> None:
    print(("ok   " if ok else "FAIL ") + name)
    if not ok:
        FAILURES.append(name)


def main() -> None:
    cfg = _config()
    logging = oci.logging.LoggingManagementClient(cfg, service_endpoint=URL)
    ingest = oci.loggingingestion.LoggingClient(cfg, service_endpoint=URL)
    search = oci.loggingsearch.LogSearchClient(cfg, service_endpoint=URL)
    monitoring = oci.monitoring.MonitoringClient(cfg, service_endpoint=URL)
    telemetry = oci.monitoring.MonitoringClient(cfg, service_endpoint=URL)
    now = datetime.now(UTC)

    logging.create_log_group(
        oci.logging.models.CreateLogGroupDetails(
            compartment_id=COMPARTMENT, display_name=f"group-{RUN}"
        )
    )
    # CreateLogGroup returns no body (the SDK's example reads only the headers), so the group is
    # found by its name in the list.
    listed = logging.list_log_groups(compartment_id=COMPARTMENT, display_name=f"group-{RUN}").data
    group = next(item for item in listed if item.display_name == f"group-{RUN}")
    _check("create log group", group.display_name == f"group-{RUN}")
    logging.create_log(
        group.id, oci.logging.models.CreateLogDetails(display_name=f"log-{RUN}", log_type="CUSTOM")
    )
    # CreateLog returns no body either: the log is found by its name in the group.
    listed_logs = logging.list_logs(group.id, display_name=f"log-{RUN}").data
    log = next(item for item in listed_logs if item.display_name == f"log-{RUN}")
    _check("create log", log.log_group_id == group.id)

    entry = oci.loggingingestion.models.LogEntry(
        data="ERROR live check", id=str(uuid.uuid4()), time=now
    )
    batch = oci.loggingingestion.models.LogEntryBatch(
        entries=[entry], source="live", type="live.logs", defaultlogentrytime=now
    )
    ingest.put_logs(
        log.id,
        oci.loggingingestion.models.PutLogsDetails(specversion="1.0", log_entry_batches=[batch]),
    )
    found = search.search_logs(
        oci.loggingsearch.models.SearchLogsDetails(
            time_start=now - timedelta(minutes=5),
            time_end=now + timedelta(minutes=1),
            search_query=f'search "{COMPARTMENT}/{group.display_name}" '
            "| where logContent = '*ERROR*'",
        )
    ).data
    _check("put logs and search them", found.summary.result_count == 1)

    point = oci.monitoring.models.Datapoint(timestamp=now, value=5.0)
    stream = oci.monitoring.models.MetricDataDetails(
        namespace="live_stats",
        name="cpu",
        compartment_id=COMPARTMENT,
        dimensions={"host": RUN},
        datapoints=[point],
    )
    written = telemetry.post_metric_data(
        oci.monitoring.models.PostMetricDataDetails(metric_data=[stream])
    ).data
    _check("post metric data", written.failed_metrics_count == 0)
    summary = monitoring.summarize_metrics_data(
        COMPARTMENT,
        oci.monitoring.models.SummarizeMetricsDataDetails(
            namespace="live_stats",
            query=f'cpu[1m]{{host = "{RUN}"}}.mean()',
            start_time=now - timedelta(hours=1),
            end_time=now + timedelta(minutes=1),
        ),
    ).data
    _check("summarize the metric", len(summary) == 1)

    if TOPIC:
        alarm = monitoring.create_alarm(
            oci.monitoring.models.CreateAlarmDetails(
                display_name=f"alarm-{RUN}",
                compartment_id=COMPARTMENT,
                metric_compartment_id=COMPARTMENT,
                namespace="live_stats",
                query=f'cpu[1m]{{host = "{RUN}"}}.mean() > 1',
                severity="WARNING",
                destinations=[TOPIC],
                is_enabled=True,
            )
        ).data
        _check("create an alarm on our topic", alarm.display_name == f"alarm-{RUN}")
        monitoring.delete_alarm(alarm.id)
    else:
        print("skip the alarm: CLOUD_LIVE_TOPIC is not set")

    logging.delete_log(group.id, log.id)
    logging.delete_log_group(group.id)
    print("failed checks:", FAILURES or "none")


if __name__ == "__main__":
    main()
