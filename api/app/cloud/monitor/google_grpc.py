"""gRPC for Google's monitor: the services and methods the server answers, and the map from each
gRPC
method to the REST method and path it means.

The message tables are in google_tables_monitor.py and google_tables_logging.py, written from the
published .proto files. A call's message is turned into the JSON the REST door gets, so each
operation is written once. A method with no form here is not served, and gRPC answers it as
unimplemented. TailLogEntries streams in both directions: each request message gets the one response
the JSON door gives, and the stream ends when the client ends its requests (see calls.py).
"""

from collections.abc import Callable, Mapping
from functools import cache
from typing import Any
from urllib.parse import quote

from google.protobuf import empty_pb2

from app.cloud.call import Refused
from app.cloud.grpc import calls, messages
from app.cloud.monitor import google_tables_logging, google_tables_monitor

MON_PACKAGE = "google.monitoring.v3"
LOG_PACKAGE = "google.logging.v2"
Form = Callable[[Mapping[str, Any]], tuple[str, str, dict[str, list[str]], dict[str, Any]]]


def _flat(value: Any, prefix: str, out: dict[str, list[str]]) -> None:
    """A message as query values: nested objects by dotted names, lists as repeated values, and
    booleans as true or false, as the REST query has them."""
    if isinstance(value, Mapping):
        for key, item in value.items():
            _flat(item, f"{prefix}.{key}" if prefix else str(key), out)
    elif isinstance(value, list):
        out[prefix] = [str(item) for item in value]
    elif isinstance(value, bool):
        out[prefix] = ["true" if value else "false"]
    else:
        out[prefix] = [str(value)]


def _path(template: str, name: str) -> str:
    return template.replace("{name}", quote(name, safe="/"))


def _form(
    verb: str,
    template: str,
    *,
    key: str = "name",
    sub: str | None = None,
    query_keys: tuple[str, ...] = (),
    mode: str = "body",
    from_sub: bool = False,
) -> Form:
    """One REST form. `key` is the request field that names the resource, and `sub` is the message
    that is the body (Create and Update calls). `query_keys` are request fields sent as query
    values,
    such as an update mask or an id. `mode` is `body`, `query` (every other field as query values,
    for reads) or `none` (no body, no query). `from_sub` takes the name from the body message, as
    the monitor's updates do."""
    if from_sub and sub is None:
        raise ValueError("A form that takes its name from the body needs the body message (sub).")

    def form(body: Mapping[str, Any]) -> tuple[str, str, dict[str, list[str]], dict[str, Any]]:
        if from_sub:
            name = str((body.get(sub or "") or {}).get("name", ""))
        else:
            name = str(body.get(key, ""))
        path = _path(template, name)
        if mode == "none":
            return verb, path, {}, {}
        rest = {item: value for item, value in body.items() if item not in (key, sub)}
        if mode == "query":
            values: dict[str, list[str]] = {}
            _flat(rest, "", values)
            return verb, path, values, {}
        query: dict[str, list[str]] = {}
        for item in query_keys:
            if item in body:
                _flat({item: body[item]}, "", query)
        payload = dict(body.get(sub) or {}) if sub else rest
        return verb, path, query, payload

    return form


_M = MON_PACKAGE
_L = LOG_PACKAGE
FORMS: dict[str, Form] = {
    f"/{_M}.MetricService/CreateTimeSeries": _form("POST", "/v3/{name}/timeSeries"),
    f"/{_M}.MetricService/CreateServiceTimeSeries": _form(
        "POST", "/v3/{name}/timeSeries:createService"
    ),
    f"/{_M}.MetricService/ListTimeSeries": _form("GET", "/v3/{name}/timeSeries", mode="query"),
    f"/{_M}.QueryService/QueryTimeSeries": _form("POST", "/v3/{name}/timeSeries:query"),
    f"/{_M}.AlertPolicyService/CreateAlertPolicy": _form(
        "POST", "/v3/{name}/alertPolicies", sub="alertPolicy"
    ),
    f"/{_M}.AlertPolicyService/GetAlertPolicy": _form("GET", "/v3/{name}", mode="none"),
    f"/{_M}.AlertPolicyService/ListAlertPolicies": _form(
        "GET", "/v3/{name}/alertPolicies", mode="query"
    ),
    f"/{_M}.AlertPolicyService/UpdateAlertPolicy": _form(
        "PATCH", "/v3/{name}", sub="alertPolicy", query_keys=("updateMask",), from_sub=True
    ),
    f"/{_M}.AlertPolicyService/DeleteAlertPolicy": _form("DELETE", "/v3/{name}", mode="none"),
    f"/{_M}.NotificationChannelService/CreateNotificationChannel": _form(
        "POST", "/v3/{name}/notificationChannels", sub="notificationChannel"
    ),
    f"/{_M}.NotificationChannelService/GetNotificationChannel": _form(
        "GET", "/v3/{name}", mode="none"
    ),
    f"/{_M}.NotificationChannelService/ListNotificationChannels": _form(
        "GET", "/v3/{name}/notificationChannels", mode="query"
    ),
    f"/{_M}.NotificationChannelService/UpdateNotificationChannel": _form(
        "PATCH", "/v3/{name}", sub="notificationChannel", query_keys=("updateMask",), from_sub=True
    ),
    f"/{_M}.NotificationChannelService/DeleteNotificationChannel": _form(
        "DELETE", "/v3/{name}", mode="none"
    ),
    f"/{_M}.NotificationChannelService/SendNotificationChannelVerificationCode": _form(
        "POST", "/v3/{name}:sendVerificationCode"
    ),
    f"/{_M}.NotificationChannelService/GetNotificationChannelVerificationCode": _form(
        "POST", "/v3/{name}:getVerificationCode"
    ),
    f"/{_M}.NotificationChannelService/VerifyNotificationChannel": _form(
        "POST", "/v3/{name}:verify"
    ),
    f"/{_M}.UptimeCheckService/CreateUptimeCheckConfig": _form(
        "POST", "/v3/{name}/uptimeCheckConfigs", sub="uptimeCheckConfig"
    ),
    f"/{_M}.UptimeCheckService/GetUptimeCheckConfig": _form("GET", "/v3/{name}", mode="none"),
    f"/{_M}.UptimeCheckService/ListUptimeCheckConfigs": _form(
        "GET", "/v3/{name}/uptimeCheckConfigs", mode="query"
    ),
    f"/{_M}.UptimeCheckService/UpdateUptimeCheckConfig": _form(
        "PATCH", "/v3/{name}", sub="uptimeCheckConfig", query_keys=("updateMask",), from_sub=True
    ),
    f"/{_M}.UptimeCheckService/DeleteUptimeCheckConfig": _form("DELETE", "/v3/{name}", mode="none"),
    f"/{_M}.UptimeCheckService/ListUptimeCheckIps": _form(
        "GET", "/v3/uptimeCheckIps", mode="query"
    ),
    f"/{_L}.LoggingServiceV2/WriteLogEntries": _form("POST", "/v2/entries:write"),
    f"/{_L}.LoggingServiceV2/ListLogEntries": _form("POST", "/v2/entries:list"),
    f"/{_L}.LoggingServiceV2/TailLogEntries": _form("POST", "/v2/entries:tail"),
    # Cloud Logging's configuration: sinks, exclusions, buckets, views and settings.
    f"/{_L}.ConfigServiceV2/ListSinks": _form(
        "GET", "/v2/{name}/sinks", key="parent", mode="query"
    ),
    f"/{_L}.ConfigServiceV2/GetSink": _form("GET", "/v2/{name}", key="sinkName", mode="none"),
    f"/{_L}.ConfigServiceV2/CreateSink": _form(
        "POST", "/v2/{name}/sinks", key="parent", sub="sink", query_keys=("uniqueWriterIdentity",)
    ),
    f"/{_L}.ConfigServiceV2/UpdateSink": _form(
        "PATCH", "/v2/{name}", key="sinkName", sub="sink", query_keys=("updateMask",)
    ),
    f"/{_L}.ConfigServiceV2/DeleteSink": _form("DELETE", "/v2/{name}", key="sinkName", mode="none"),
    f"/{_L}.ConfigServiceV2/ListExclusions": _form(
        "GET", "/v2/{name}/exclusions", key="parent", mode="query"
    ),
    f"/{_L}.ConfigServiceV2/GetExclusion": _form("GET", "/v2/{name}", mode="none"),
    f"/{_L}.ConfigServiceV2/CreateExclusion": _form(
        "POST", "/v2/{name}/exclusions", key="parent", sub="exclusion"
    ),
    f"/{_L}.ConfigServiceV2/UpdateExclusion": _form(
        "PATCH", "/v2/{name}", sub="exclusion", query_keys=("updateMask",)
    ),
    f"/{_L}.ConfigServiceV2/DeleteExclusion": _form("DELETE", "/v2/{name}", mode="none"),
    f"/{_L}.ConfigServiceV2/ListBuckets": _form(
        "GET", "/v2/{name}/buckets", key="parent", mode="query"
    ),
    f"/{_L}.ConfigServiceV2/GetBucket": _form("GET", "/v2/{name}", mode="none"),
    f"/{_L}.ConfigServiceV2/CreateBucket": _form(
        "POST", "/v2/{name}/buckets", key="parent", sub="bucket", query_keys=("bucketId",)
    ),
    f"/{_L}.ConfigServiceV2/UpdateBucket": _form(
        "PATCH", "/v2/{name}", sub="bucket", query_keys=("updateMask",)
    ),
    f"/{_L}.ConfigServiceV2/DeleteBucket": _form("DELETE", "/v2/{name}", mode="none"),
    f"/{_L}.ConfigServiceV2/UndeleteBucket": _form("POST", "/v2/{name}:undelete", mode="none"),
    f"/{_L}.ConfigServiceV2/ListViews": _form(
        "GET", "/v2/{name}/views", key="parent", mode="query"
    ),
    f"/{_L}.ConfigServiceV2/GetView": _form("GET", "/v2/{name}", mode="none"),
    f"/{_L}.ConfigServiceV2/CreateView": _form(
        "POST", "/v2/{name}/views", key="parent", sub="view", query_keys=("viewId",)
    ),
    f"/{_L}.ConfigServiceV2/UpdateView": _form(
        "PATCH", "/v2/{name}", sub="view", query_keys=("updateMask",)
    ),
    f"/{_L}.ConfigServiceV2/DeleteView": _form("DELETE", "/v2/{name}", mode="none"),
    f"/{_L}.ConfigServiceV2/GetSettings": _form("GET", "/v2/{name}/settings", mode="none"),
    f"/{_L}.ConfigServiceV2/UpdateSettings": _form(
        "PATCH", "/v2/{name}/settings", sub="settings", query_keys=("updateMask",)
    ),
    f"/{_L}.ConfigServiceV2/GetCmekSettings": _form("GET", "/v2/{name}/cmekSettings", mode="none"),
    f"/{_L}.ConfigServiceV2/UpdateCmekSettings": _form(
        "PATCH", "/v2/{name}/cmekSettings", sub="cmekSettings", query_keys=("updateMask",)
    ),
    # Log-based metrics.
    f"/{_L}.MetricsServiceV2/ListLogMetrics": _form(
        "GET", "/v2/{name}/metrics", key="parent", mode="query"
    ),
    f"/{_L}.MetricsServiceV2/GetLogMetric": _form(
        "GET", "/v2/{name}", key="metricName", mode="none"
    ),
    f"/{_L}.MetricsServiceV2/CreateLogMetric": _form(
        "POST", "/v2/{name}/metrics", key="parent", sub="metric"
    ),
    f"/{_L}.MetricsServiceV2/UpdateLogMetric": _form(
        "PUT", "/v2/{name}", key="metricName", sub="metric"
    ),
    f"/{_L}.MetricsServiceV2/DeleteLogMetric": _form(
        "DELETE", "/v2/{name}", key="metricName", mode="none"
    ),
}


def rest_form(
    path: str, body: Mapping[str, Any]
) -> tuple[str, str, dict[str, list[str]], dict[str, Any]]:
    """The REST (method, path, query, body) a gRPC call means. A method with no form keeps its
    path, so the route table refuses it as not found."""
    form = FORMS.get(path)
    if form is None:
        return "POST", path, {}, dict(body)
    return form(body)


# The unary methods served: (gRPC method, request table name, response table name or None for
# Empty).
MONITOR_METHODS: dict[str, list[tuple[str, str, str | None]]] = {
    "MetricService": [
        ("CreateTimeSeries", "CreateTimeSeriesRequest", None),
        ("CreateServiceTimeSeries", "CreateTimeSeriesRequest", None),
        ("ListTimeSeries", "ListTimeSeriesRequest", "ListTimeSeriesResponse"),
    ],
    "QueryService": [("QueryTimeSeries", "QueryTimeSeriesRequest", "QueryTimeSeriesResponse")],
    "AlertPolicyService": [
        ("CreateAlertPolicy", "CreateAlertPolicyRequest", "AlertPolicy"),
        ("GetAlertPolicy", "GetAlertPolicyRequest", "AlertPolicy"),
        ("ListAlertPolicies", "ListAlertPoliciesRequest", "ListAlertPoliciesResponse"),
        ("UpdateAlertPolicy", "UpdateAlertPolicyRequest", "AlertPolicy"),
        ("DeleteAlertPolicy", "DeleteAlertPolicyRequest", None),
    ],
    "NotificationChannelService": [
        ("CreateNotificationChannel", "CreateNotificationChannelRequest", "NotificationChannel"),
        ("GetNotificationChannel", "GetNotificationChannelRequest", "NotificationChannel"),
        (
            "ListNotificationChannels",
            "ListNotificationChannelsRequest",
            "ListNotificationChannelsResponse",
        ),
        ("UpdateNotificationChannel", "UpdateNotificationChannelRequest", "NotificationChannel"),
        ("DeleteNotificationChannel", "DeleteNotificationChannelRequest", None),
        (
            "SendNotificationChannelVerificationCode",
            "SendNotificationChannelVerificationCodeRequest",
            None,
        ),
        (
            "GetNotificationChannelVerificationCode",
            "GetNotificationChannelVerificationCodeRequest",
            "GetNotificationChannelVerificationCodeResponse",
        ),
        ("VerifyNotificationChannel", "VerifyNotificationChannelRequest", "NotificationChannel"),
    ],
    "UptimeCheckService": [
        ("CreateUptimeCheckConfig", "CreateUptimeCheckConfigRequest", "UptimeCheckConfig"),
        ("GetUptimeCheckConfig", "GetUptimeCheckConfigRequest", "UptimeCheckConfig"),
        (
            "ListUptimeCheckConfigs",
            "ListUptimeCheckConfigsRequest",
            "ListUptimeCheckConfigsResponse",
        ),
        ("UpdateUptimeCheckConfig", "UpdateUptimeCheckConfigRequest", "UptimeCheckConfig"),
        ("DeleteUptimeCheckConfig", "DeleteUptimeCheckConfigRequest", None),
        ("ListUptimeCheckIps", "ListUptimeCheckIpsRequest", "ListUptimeCheckIpsResponse"),
    ],
}
LOGGING_METHODS: dict[str, list[tuple[str, str, str | None]]] = {
    "LoggingServiceV2": [
        ("WriteLogEntries", "WriteLogEntriesRequest", "WriteLogEntriesResponse"),
        ("ListLogEntries", "ListLogEntriesRequest", "ListLogEntriesResponse"),
        ("TailLogEntries", "TailLogEntriesRequest", "TailLogEntriesResponse"),
    ],
    "ConfigServiceV2": [
        ("ListSinks", "ListSinksRequest", "ListSinksResponse"),
        ("GetSink", "GetSinkRequest", "LogSink"),
        ("CreateSink", "CreateSinkRequest", "LogSink"),
        ("UpdateSink", "UpdateSinkRequest", "LogSink"),
        ("DeleteSink", "DeleteSinkRequest", None),
        ("ListExclusions", "ListExclusionsRequest", "ListExclusionsResponse"),
        ("GetExclusion", "GetExclusionRequest", "LogExclusion"),
        ("CreateExclusion", "CreateExclusionRequest", "LogExclusion"),
        ("UpdateExclusion", "UpdateExclusionRequest", "LogExclusion"),
        ("DeleteExclusion", "DeleteExclusionRequest", None),
        ("ListBuckets", "ListBucketsRequest", "ListBucketsResponse"),
        ("GetBucket", "GetBucketRequest", "LogBucket"),
        ("CreateBucket", "CreateBucketRequest", "LogBucket"),
        ("UpdateBucket", "UpdateBucketRequest", "LogBucket"),
        ("DeleteBucket", "DeleteBucketRequest", None),
        ("UndeleteBucket", "UndeleteBucketRequest", None),
        ("ListViews", "ListViewsRequest", "ListViewsResponse"),
        ("GetView", "GetViewRequest", "LogView"),
        ("CreateView", "CreateViewRequest", "LogView"),
        ("UpdateView", "UpdateViewRequest", "LogView"),
        ("DeleteView", "DeleteViewRequest", None),
        ("GetSettings", "GetSettingsRequest", "Settings"),
        ("UpdateSettings", "UpdateSettingsRequest", "Settings"),
        ("GetCmekSettings", "GetCmekSettingsRequest", "CmekSettings"),
        ("UpdateCmekSettings", "UpdateCmekSettingsRequest", "CmekSettings"),
    ],
    "MetricsServiceV2": [
        ("ListLogMetrics", "ListLogMetricsRequest", "ListLogMetricsResponse"),
        ("GetLogMetric", "GetLogMetricRequest", "LogMetric"),
        ("CreateLogMetric", "CreateLogMetricRequest", "LogMetric"),
        ("UpdateLogMetric", "UpdateLogMetricRequest", "LogMetric"),
        ("DeleteLogMetric", "DeleteLogMetricRequest", None),
    ],
}
# The methods that stream in both directions. The others are unary.
BIDI_METHODS = frozenset({"TailLogEntries"})


@cache
def _classes() -> dict[str, type]:
    """The message classes, built once, at first use."""
    found: dict[str, type] = {}
    found.update(
        messages.build(
            MON_PACKAGE,
            "google/monitoring/v3/serve_table.proto",
            google_tables_monitor.MON_MESSAGES,
            google_tables_monitor.MON_ENUMS,
        )
    )
    found.update(
        messages.build(
            LOG_PACKAGE,
            "google/logging/v2/serve_table.proto",
            google_tables_logging.LOG_MESSAGES,
            google_tables_logging.LOG_ENUMS,
        )
    )
    return found


def _checked(invoke: calls.Invoke) -> calls.Invoke:
    """The same call, but a reply that carries an error object is raised as a refusal. The JSON door
    answers a partly written batch with a 400 body, and gRPC must not answer it as a success."""

    async def call(path: str, headers: Mapping[str, str], body: dict[str, Any]) -> dict[str, Any]:
        reply = await invoke(path, headers, body)
        error = reply.get("error")
        if isinstance(error, dict):
            raise Refused(
                str(error.get("status", "UNKNOWN")),
                str(error.get("message", "")),
                int(error.get("code", 500)),
            )
        return reply

    return call


def _service(
    package: str, name: str, methods: list[tuple[str, str, str | None]], invoke: calls.Invoke
) -> Any:
    table = _classes()
    served = [
        calls.Method(
            f"/{package}.{name}/{method}",
            table[request],
            table[response] if response else empty_pb2.Empty,
            client_streams=method in BIDI_METHODS,
            server_streams=method in BIDI_METHODS,
        )
        for method, request, response in methods
    ]
    return calls.service(f"{package}.{name}", served, invoke)


def services(invoke: calls.Invoke) -> list[Any]:
    """The generic handlers of the services, each method answered through `invoke`."""
    serve = _checked(invoke)
    handlers = [
        _service(MON_PACKAGE, name, methods, serve) for name, methods in MONITOR_METHODS.items()
    ]
    handlers += [
        _service(LOG_PACKAGE, name, methods, serve) for name, methods in LOGGING_METHODS.items()
    ]
    return handlers
