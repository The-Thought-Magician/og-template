"""What a Cloud Run resource asks for, checked before anything starts.

Each field is either accepted (it does what it says here), or refused with one plain sentence that
names what this machine cannot do. A field that is not in either table is refused as unknown, as
Google's own calls do. Output-only fields from a client's earlier read are ignored, as Google
ignores them.
"""

import re
from dataclasses import dataclass, field
from typing import Any

from app.cloud.compute.settings_google_containers import GoogleContainersSettings
from app.cloud.topics import google_values as v

# Fields the server sets. Clients send them back from a read, and Google ignores them on input.
OUTPUT_ONLY = frozenset(
    {
        "name",
        "uid",
        "generation",
        "createTime",
        "updateTime",
        "deleteTime",
        "expireTime",
        "creator",
        "lastModifier",
        "conditions",
        "terminalCondition",
        "observedGeneration",
        "reconciling",
        "etag",
        "uri",
        "urls",
        "latestReadyRevision",
        "latestCreatedRevision",
        "trafficStatuses",
        "satisfiesPzs",
        "instanceSplitStatuses",
        "executionCount",
        "latestCreatedExecution",
        "buildInfo",
        "logUri",
    }
)
TIMEOUT = "Request timeouts are not enforced on this machine, so no timeout is kept."
CONCURRENCY = (
    "Requests per instance are not limited here: the one instance takes them as they come."
)
SESSION = "Session affinity is not built on this machine."
SERVICE_ACCOUNT = "Service accounts are not built: the container runs with no cloud identity."
VPC = "VPC access is not built: the container has no private network to join."
ENCRYPTION = (
    "Customer encryption keys are not built: the data is not encrypted with a customer key."
)
NODES = "Node selectors are not built: every container runs on this machine."
MESH = "Service mesh is not built on this machine."
SANDBOX = "Sandboxes are not built on this machine."
IDENTITY = "Workload identity is not built: the container has no cloud identity."
NETWORK = "Ambient networking is not built on this machine."
GPU = "GPUs are not built on this machine."
ANNOTATIONS = "Annotations have no effect on this machine, so they are not kept."
BUILD = "Building from source is not run here: send an image that is already built."
IAP = "Identity-aware proxy is not built on this machine."
SSH = "SSH into an instance is not built on this machine."
BINARY = "Binary authorization is not built on this machine."
MULTI_REGION = "Multi-region settings are not built: one machine runs each service."
CUSTOM_AUDIENCE = "Custom audiences are not built: the token checks are not run on this machine."
THREAT = "Threat detection is not built on this machine."
COMMAND = (
    "The command and arguments cannot be set here: the image runs with the command it was built "
    "with."
)
WORKDIR = "A working folder cannot be set here: the image runs in the folder it was built with."
DEPENDS = "Containers that depend on each other are not built: a revision runs one container here."
PROBE = (
    "Health probes are not run on this machine: the container is started and stopped, not probed."
)
VALUE_SOURCE = "Secret references are not mounted here: send the value as plain text."
VOLUME_TYPE = (
    "Only empty folders (emptyDir) can be mounted here; cloud disks and shares are not built."
)
SUB_PATH = "A sub-path of a volume is not built: mount the whole empty folder."
CPU_IDLE = (
    "CPU is always on here: the container is not throttled between requests, so cpuIdle must be "
    "false."
)
BOOST = "Startup CPU boost is not built on this machine."
INGRESS = (
    "Only traffic from this machine is reached, so the ingress setting must be the default (all)."
)
PORT_NAME = "Only the HTTP/1 port name (http1) or no name is supported here."
REVISIONS = "Only one revision takes the traffic here: send all of it to the latest revision."
TAG = "Tags on revisions are not built on this machine."
INSTANCE_SPLIT = "Instance splits are not built: a worker pool runs one revision here."
SCALE_MODE = (
    "Manual and utilization-based scaling are not built here: the scale is the minimum and maximum."
)
ONE_INSTANCE = "Only one instance runs on this machine: maxInstanceCount must be 1 or left out."
RUN = (
    "Jobs are not run on this machine: the container driver does not report exit codes, so a run "
    "is refused."
)
DELAY = "Delayed executions are not built on this machine."
TOKENS = "Run tokens are not built: a job run is refused here, so no token is used."
IMAGE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/@-]{0,254}")
ENV_KEY = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,127}")
MEMORY = re.compile(r"[1-9][0-9]{0,4}(Mi|Gi)")
CPU = re.compile(r"[0-9]{1,2}(\.[0-9]{1,3})?")
DEFAULT_PORT = 8080
DEFAULT_CPU = 1.0
DEFAULT_MEMORY_MB = 512
MAX_ENV = 64
MAX_ENV_VALUE = 4096
TASKS_MAX = 10000
LATEST = "TRAFFIC_TARGET_ALLOCATION_TYPE_LATEST"
BY_REVISION = "TRAFFIC_TARGET_ALLOCATION_TYPE_REVISION"

# Refusals shared by the three kinds of template: each names what this machine does not build.
TEMPLATE_REFUSE: dict[str, str] = {
    "timeout": TIMEOUT,
    "maxInstanceRequestConcurrency": CONCURRENCY,
    "sessionAffinity": SESSION,
    "serviceAccount": SERVICE_ACCOUNT,
    "vpcAccess": VPC,
    "encryptionKey": ENCRYPTION,
    "encryptionKeyRevocationAction": ENCRYPTION,
    "encryptionKeyShutdownDuration": ENCRYPTION,
    "nodeSelector": NODES,
    "serviceMesh": MESH,
    "sandboxes": SANDBOX,
    "workloadIdentityConfig": IDENTITY,
    "ambientNetworking": NETWORK,
    "gpuZonalRedundancyDisabled": GPU,
    "annotations": ANNOTATIONS,
}
REVISION_ACCEPT = frozenset(
    {
        "containers",
        "volumes",
        "labels",
        "revision",
        "scaling",
        "executionEnvironment",
        "healthCheckDisabled",
        "client",
        "clientVersion",
    }
)
TASK_ACCEPT = frozenset(
    {"containers", "volumes", "maxRetries", "executionEnvironment", "client", "clientVersion"}
)
SERVICE_ACCEPT = frozenset(
    {
        "description",
        "labels",
        "template",
        "traffic",
        "scaling",
        "ingress",
        "launchStage",
        "client",
        "clientVersion",
        "invokerIamDisabled",
        "defaultUriDisabled",
    }
)
SERVICE_REFUSE: dict[str, str] = {
    "annotations": ANNOTATIONS,
    "binaryAuthorization": BINARY,
    "buildConfig": BUILD,
    "customAudiences": CUSTOM_AUDIENCE,
    "functionalType": "Functional types are not built on this machine.",
    "iapEnabled": IAP,
    "sshEnabled": SSH,
    "threatDetectionEnabled": THREAT,
    "multiRegionSettings": MULTI_REGION,
}
POOL_ACCEPT = frozenset(
    {"description", "labels", "template", "scaling", "launchStage", "client", "clientVersion"}
)
POOL_REFUSE: dict[str, str] = {
    "instanceSplits": INSTANCE_SPLIT,
    "annotations": ANNOTATIONS,
    "binaryAuthorization": BINARY,
    "customAudiences": CUSTOM_AUDIENCE,
    "threatDetectionEnabled": THREAT,
    "multiRegionSettings": MULTI_REGION,
}
JOB_ACCEPT = frozenset({"labels", "template", "launchStage", "client", "clientVersion"})
JOB_REFUSE: dict[str, str] = {
    "annotations": ANNOTATIONS,
    "binaryAuthorization": BINARY,
    "startExecutionToken": TOKENS,
    "runExecutionToken": TOKENS,
}
EXEC_ACCEPT = frozenset(
    {"labels", "taskCount", "parallelism", "template", "clientVersion", "client"}
)
EXEC_REFUSE: dict[str, str] = {"annotations": ANNOTATIONS, "delayExecution": DELAY}
CONTAINER_ACCEPT = frozenset({"image", "name", "env", "ports", "resources", "volumeMounts"})
CONTAINER_REFUSE: dict[str, str] = {
    "command": COMMAND,
    "args": COMMAND,
    "workingDir": WORKDIR,
    "dependsOn": DEPENDS,
    "startupProbe": PROBE,
    "livenessProbe": PROBE,
    "readinessProbe": PROBE,
    "buildConfig": BUILD,
    "sourceCode": BUILD,
    "baseImageUri": BUILD,
    "sandboxLauncher": SANDBOX,
}


@dataclass(frozen=True)
class Container:
    """The one container of a revision, as the driver is asked to run it."""

    image: str
    memory_mb: int
    cpus: float
    env: dict[str, str]
    # The port the container listens on, or None for a worker pool or a job, which listens on
    # nothing.
    port: int | None
    # Empty folder name as sent -> path inside the container.
    mounts: dict[str, str]


@dataclass(frozen=True)
class Parsed:
    """A resource as the handlers need it: what to store, and what to start."""

    # The resource without output-only fields, as it is stored.
    body: dict[str, Any]
    # The accepted template of the revision, as stored. For a job, the task template.
    template: dict[str, Any]
    container: Container
    # Empty folder name as sent -> size in MB.
    volumes: dict[str, int] = field(default_factory=dict)
    # Traffic for a service, normalised to one entry. Empty for the other kinds.
    traffic: list[dict[str, Any]] = field(default_factory=list)
    revision_name: str = ""


def check_fields(
    body: Any, accept: frozenset[str], refuse: dict[str, str], what: str
) -> dict[str, Any]:
    """Refuses unknown fields and the refused ones that are set. Returns the accepted ones, as
    sent."""
    if not isinstance(body, dict):
        raise v.bad(f"A {what} is an object.")
    out: dict[str, Any] = {}
    for key, value in body.items():
        # A name is output only at the top of a service, but an input of a variable or a port.
        if key in accept:
            out[key] = value
        elif key in OUTPUT_ONLY:
            continue
        elif key in refuse:
            if value not in (None, "", False, {}, []):
                raise v.later(refuse[key])
        else:
            raise v.bad(f"{key} is not a field of a {what}.")
    return out


def memory_mb(value: Any, what: str) -> int:
    """A memory size as Google writes it: 512Mi or 1Gi. Anything else is refused."""
    if not isinstance(value, str) or MEMORY.fullmatch(value) is None:
        raise v.bad(f"{what} must be a memory size such as 512Mi or 1Gi.")
    number = int(value[:-2])  # the unit is Mi or Gi, two letters
    return number if value.endswith("Mi") else number * 1024


def cpus_of(value: Any) -> float:
    if not isinstance(value, str) or CPU.fullmatch(value) is None or float(value) <= 0:
        raise v.bad("The CPU limit must be a number such as 1 or 0.5.")
    return float(value)


def limits_of(resources: Any) -> tuple[float, int]:
    """The CPU and memory of a container: the limits it names, or the defaults when it names
    none."""
    if resources is None:
        return DEFAULT_CPU, DEFAULT_MEMORY_MB
    fields = check_fields(
        resources,
        frozenset({"limits"}),
        {"cpuIdle": CPU_IDLE, "startupCpuBoost": BOOST},
        "resources",
    )
    limits = fields.get("limits") or {}
    if not isinstance(limits, dict):
        raise v.bad("The limits must be an object.")
    extra = set(limits) - {"cpu", "memory"}
    if extra:
        raise v.later("Only CPU and memory limits are built on this machine.")
    cpu = cpus_of(limits["cpu"]) if "cpu" in limits else DEFAULT_CPU
    mem = (
        memory_mb(limits["memory"], "The memory limit") if "memory" in limits else DEFAULT_MEMORY_MB
    )
    return cpu, mem


def env_of(items: Any) -> dict[str, str]:
    if items is None:
        return {}
    if not isinstance(items, list) or len(items) > MAX_ENV:
        raise v.bad(f"Variables must be a list of at most {MAX_ENV} items.")
    out: dict[str, str] = {}
    for item in items:
        if not isinstance(item, dict):
            raise v.bad("A variable must be an object with a name and a value.")
        fields = check_fields(
            item, frozenset({"name", "value"}), {"valueSource": VALUE_SOURCE}, "variable"
        )
        name, value = fields.get("name"), fields.get("value", "")
        if not isinstance(name, str) or ENV_KEY.fullmatch(name) is None or name in out:
            raise v.bad(
                "A variable name is unique, with letters, digits and underscores, not starting "
                "with a digit."
            )
        text = v.text_of(value, "A variable value", MAX_ENV_VALUE)
        out[name] = text
    return out


def port_of(items: Any) -> int | None:
    """One port at most, as Cloud Run takes. A worker pool sends none."""
    if items is None:
        return None
    if not isinstance(items, list) or len(items) > 1:
        raise v.later("Only one port per container is built on this machine.")
    if not items:
        return None
    fields = check_fields(items[0], frozenset({"containerPort", "name"}), {}, "port")
    if fields.get("name", "") not in ("", "http1"):
        raise v.later(PORT_NAME)
    port = v.whole(fields.get("containerPort"), "containerPort", 1, 65535, DEFAULT_PORT)
    return port


def container_of(item: Any, kind: str, limits: GoogleContainersSettings) -> Container:
    """One container. The image is a name the app may pull; the port is kept only for a service."""
    if not isinstance(item, dict):
        raise v.bad("A container is an object.")
    fields = check_fields(item, CONTAINER_ACCEPT, CONTAINER_REFUSE, "container")
    image = fields.get("image")
    if not isinstance(image, str) or IMAGE.fullmatch(image) is None:
        raise v.bad("A container needs an image name of letters, digits and the usual separators.")
    cpu, mem = limits_of(fields.get("resources"))
    port = port_of(fields.get("ports"))
    # A service listens on 8080 unless it names a port, as Cloud Run does. Other kinds listen on
    # nothing.
    port = (port or DEFAULT_PORT) if kind == "service" else None
    mounts: dict[str, str] = {}
    for mount in fields.get("volumeMounts") or []:
        part = check_fields(
            mount, frozenset({"name", "mountPath"}), {"subPath": SUB_PATH}, "volume mount"
        )
        path = part.get("mountPath", "")
        if not isinstance(path, str) or not path.startswith("/"):
            raise v.bad("A mount path is an absolute path inside the container.")
        mounts[v.text_of(part.get("name"), "A volume name")] = path
    return Container(
        image=image,
        memory_mb=mem,
        cpus=cpu,
        env=env_of(fields.get("env")),
        port=port,
        mounts=mounts,
    )


def volumes_of(items: Any, limits: GoogleContainersSettings) -> dict[str, int]:
    """Empty folders only. Each has a size, or the default one; the count and the size are
    capped."""
    if items is None:
        return {}
    if not isinstance(items, list) or len(items) > limits.google_containers_max_volumes:
        raise v.later(
            f"A revision mounts at most {limits.google_containers_max_volumes} empty folders here."
        )
    out: dict[str, int] = {}
    for item in items:
        fields = check_fields(
            item,
            frozenset({"name", "emptyDir"}),
            {
                "cloudSqlInstance": VOLUME_TYPE,
                "secret": VOLUME_TYPE,
                "gcs": VOLUME_TYPE,
                "nfs": VOLUME_TYPE,
            },
            "volume",
        )
        empty = fields.get("emptyDir")
        if not isinstance(empty, dict):
            raise v.later(VOLUME_TYPE)
        extra = check_fields(empty, frozenset({"medium", "sizeLimit"}), {}, "empty folder")
        if extra.get("medium", "") != "":
            raise v.later("Only folders on disk are built; a folder held in memory is not.")
        size = limits.google_containers_volume_mb
        if "sizeLimit" in extra:
            size = memory_mb(extra["sizeLimit"], "The folder size")
        if size > limits.google_containers_max_volume_mb:
            raise v.bad("A folder is larger than the largest this machine allows.")
        out[v.text_of(fields.get("name"), "A volume name")] = size
    return out


def scaling_of(scaling: Any, kind: str) -> dict[str, Any]:
    """A minimum and a maximum; one instance at most. Scale to zero is not done: one instance keeps
    running."""
    if scaling is None:
        return {}
    refuse = {"manualInstanceCount": SCALE_MODE, "scalingMode": SCALE_MODE}
    if kind == "service":
        refuse |= {"cpuUtilization": SCALE_MODE, "concurrencyUtilization": SCALE_MODE}
    if kind == "worker_pool":
        refuse |= {"cpuScaling": SCALE_MODE}
    fields = check_fields(
        scaling, frozenset({"minInstanceCount", "maxInstanceCount"}), refuse, "scaling"
    )
    low = v.whole(fields.get("minInstanceCount"), "minInstanceCount", 0, 1, 0)
    if isinstance(fields.get("maxInstanceCount"), int) and fields["maxInstanceCount"] > 1:
        raise v.later(ONE_INSTANCE)
    high = v.whole(fields.get("maxInstanceCount"), "maxInstanceCount", 0, 1, 1)
    return {"minInstanceCount": low, "maxInstanceCount": high}


def traffic_of(items: Any) -> list[dict[str, Any]]:
    """All traffic to the latest revision, or to a named one. A split or a tag is refused."""
    if not items:
        return [{"type": LATEST, "percent": 100}]
    if not isinstance(items, list) or len(items) != 1:
        raise v.later(REVISIONS)
    fields = check_fields(
        items[0], frozenset({"type", "revision", "percent"}), {"tag": TAG}, "traffic target"
    )
    if fields.get("percent", 100) != 100:
        raise v.later(REVISIONS)
    kind = fields.get("type", LATEST)
    if kind in ("", "TRAFFIC_TARGET_ALLOCATION_TYPE_UNSPECIFIED", LATEST):
        return [{"type": LATEST, "percent": 100}]
    if kind == BY_REVISION:
        name = v.text_of(fields.get("revision", ""), "The revision of a traffic target")
        if name == "":
            raise v.bad("A traffic target by revision names the revision.")
        return [{"type": BY_REVISION, "revision": name, "percent": 100}]
    raise v.bad("A traffic type is LATEST or REVISION.")


def ingress_of(value: Any) -> None:
    if value not in (None, "", "INGRESS_TRAFFIC_ALL", "INGRESS_TRAFFIC_UNSPECIFIED"):
        raise v.later(INGRESS)


def template_of(
    kind: str, template: Any, limits: GoogleContainersSettings
) -> tuple[dict[str, Any], Container, dict[str, int]]:
    """The accepted template of a service, worker pool or job task, the one container, and the
    folders."""
    if not isinstance(template, dict):
        raise v.bad("A template is an object with one container.")
    accept = TASK_ACCEPT if kind == "job" else REVISION_ACCEPT
    stored = check_fields(template, accept, TEMPLATE_REFUSE, "template")
    items = stored.get("containers")
    if not isinstance(items, list) or not items:
        raise v.bad("A template needs one container.")
    if len(items) > 1:
        raise v.later(DEPENDS)
    volumes = volumes_of(stored.get("volumes"), limits)
    container = container_of(items[0], kind, limits)
    for volume in container.mounts:
        if volume not in volumes:
            raise v.bad("A volume mount names a volume that the template does not have.")
    for volume in volumes:
        if volume not in container.mounts:
            raise v.bad("An empty folder is declared but not mounted: mount it or remove it.")
    if "scaling" in stored:
        stored["scaling"] = scaling_of(stored["scaling"], kind)
    return stored, container, volumes


def parse_service(
    body: dict[str, Any], revision_id: str, limits: GoogleContainersSettings
) -> Parsed:
    fields = check_fields(body, SERVICE_ACCEPT, SERVICE_REFUSE, "service")
    ingress_of(fields.get("ingress"))
    template, container, volumes = template_of("service", fields.get("template") or {}, limits)
    traffic = traffic_of(fields.get("traffic"))
    kept = dict(fields)
    kept["template"] = template
    kept["traffic"] = traffic
    if "scaling" in kept:
        kept["scaling"] = scaling_of(kept["scaling"], "service")
    return Parsed(kept, template, container, volumes, traffic, revision_id)


def parse_worker_pool(
    body: dict[str, Any], revision_id: str, limits: GoogleContainersSettings
) -> Parsed:
    fields = check_fields(body, POOL_ACCEPT, POOL_REFUSE, "worker pool")
    template, container, volumes = template_of("worker_pool", fields.get("template") or {}, limits)
    kept = dict(fields)
    kept["template"] = template
    if "scaling" in kept:
        kept["scaling"] = scaling_of(kept["scaling"], "worker_pool")
    return Parsed(kept, template, container, volumes, [], revision_id)


def parse_job(body: dict[str, Any], limits: GoogleContainersSettings) -> Parsed:
    fields = check_fields(body, JOB_ACCEPT, JOB_REFUSE, "job")
    outer = check_fields(
        fields.get("template") or {}, EXEC_ACCEPT, EXEC_REFUSE, "execution template"
    )
    tasks = v.whole(outer.get("taskCount"), "taskCount", 1, TASKS_MAX, 1)
    parallel = v.whole(outer.get("parallelism"), "parallelism", 0, tasks, 0)
    task, container, volumes = template_of("job", outer.get("template") or {}, limits)
    outer["taskCount"], outer["parallelism"] = tasks, parallel
    outer["template"] = task
    kept = dict(fields)
    kept["template"] = outer
    return Parsed(kept, task, container, volumes, [], "")
