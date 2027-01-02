"""What a function and a build may be, checked before anything is stored or run.

A field this server does not do is refused with one sentence that says what to do instead. A field
the client sets to its default is accepted. Nothing is accepted and ignored.
"""

from typing import Any

from app.cloud.compute import google_functions_values as x
from app.cloud.compute.settings_google_functions import GoogleFunctionsSettings
from app.cloud.topics import google_values as v

TIMEOUT_MAX = 3600
BUILD_STEPS_MAX = 100
ARGS_MAX = 64
ARG_MAX = 4096

FUNCTION_LATER = {
    "eventTrigger": "Event triggers are not built: this server has no Eventarc, so use an HTTP "
    "function.",
    "kmsKeyName": "Customer keys are not built: this server keeps the keys of its own data.",
    "upgradeInfo": "Function upgrades are not built: redeploy the function instead.",
}
FUNCTION_BUILD_LATER = {
    "serviceAccount": "Build service accounts are not built: builds run on this machine.",
    "workerPool": "Private worker pools are not built: builds run on this machine.",
    "dockerRepository": "Pushing images to a registry is not built: images stay on this machine.",
    "dockerRegistry": "Pushing images to a registry is not built: images stay on this machine.",
    "automaticUpdatePolicy": "Automatic base image updates are not built.",
    "onDeployUpdatePolicy": "Automatic base image updates are not built.",
}
SERVICE_LATER = {
    "secretEnvironmentVariables": "Secret variables are not built: put plain values in "
    "environmentVariables.",
    "secretVolumes": "Secret volumes are not built.",
    "vpcConnector": "VPC connectors are not built.",
    "directVpcNetworkInterface": "Direct VPC access is not built.",
    "directVpcEgress": "Direct VPC access is not built.",
    "vpcConnectorEgressSettings": "VPC connectors are not built.",
    "serviceAccountEmail": "Service accounts are not built: the function has no cloud identity.",
    "binaryAuthorizationPolicy": "Binary authorization is not built.",
}
# Build fields that name another source or a secret: refused, with the sentence for each.
BUILD_SOURCE_LATER = {
    "repoSource": "Building from a repository is not built: upload the source archive.",
    "gitSource": "Building from a Git address is not built: upload the source archive.",
    "connectedRepository": "Connected repositories are not built: upload the source archive.",
    "developerConnectConfig": "Developer Connect sources are not built: upload the source archive.",
}
BUILD_LATER_TOP = {
    "substitutions": "Substitutions are not built: write the values into the steps.",
    "secrets": "Build secrets are not built: use plain values.",
    "availableSecrets": "Build secrets are not built: use plain values.",
    "images": "Pushing images to a registry is not built: images stay on this machine.",
    "artifacts": "Build artifacts are not built: the results stay on this machine.",
    "dependencies": "Build dependencies are not built.",
    "queueTtl": "Queue time limits are not built.",
    "serviceAccount": "Build service accounts are not built: builds run on this machine.",
}
# Option values that are the default: any other value is refused.
BUILD_OPTION_DEFAULTS = {
    "machineType": ("UNSPECIFIED", ""),
    "logging": ("LOGGING_UNSPECIFIED", ""),
    "logStreamingOption": ("STREAM_DEFAULT", ""),
    "substitutionOption": ("MUST_MATCH", ""),
    "requestedVerifyOption": ("NOT_VERIFIED", ""),
    "defaultLogsBucketBehavior": ("DEFAULT_LOGS_BUCKET_BEHAVIOR_UNSPECIFIED", ""),
}


def section(body: dict[str, Any], key: str) -> dict[str, Any]:
    """A nested object of the body, or an empty one when it is missing."""
    value = body.get(key)
    if value in (None, {}):
        return {}
    if not isinstance(value, dict):
        raise v.bad(f"{key} must be an object.")
    return value


def source_token(source: dict[str, Any]) -> str:
    """The upload token of a source given as storageSource. Only our own uploads can be built."""
    storage = section(source, "storageSource")
    if not storage:
        raise v.bad(
            "The source must be an uploaded archive: send storageSource from generateUploadUrl."
        )
    return x.token_of(v.text_of(storage.get("object"), "storageSource.object", 64))


def function_body(
    body: dict[str, Any], limits: dict[str, float], fn: GoogleFunctionsSettings
) -> dict[str, Any]:
    """The stored shape of a function the client sent, with every field checked.

    `limits` holds the container limits: `memory_mb` and `cpus`, the most one function may have.
    """
    v.refuse_fields(body, FUNCTION_LATER)
    if body.get("environment") not in (None, "", "ENVIRONMENT_UNSPECIFIED", "GEN_2"):
        raise v.later("1st gen functions are not built: create a 2nd gen function (GEN_2).")
    build = section(body, "buildConfig")
    service = section(body, "serviceConfig")
    v.refuse_fields(build, FUNCTION_BUILD_LATER)
    v.refuse_fields(service, SERVICE_LATER)
    runtime = v.text_of(build.get("runtime"), "runtime", 64)
    if runtime not in fn.google_functions_runtimes:
        raise v.bad(f"This server has no image for the runtime {runtime}; see the runtimes list.")
    entry = v.text_of(build.get("entryPoint"), "entryPoint", 256)
    if not entry:
        raise v.bad("entryPoint names the function in the source, and is required.")
    source = section(build, "source")
    v.refuse_fields(
        source,
        {"repoSource": BUILD_SOURCE_LATER["repoSource"], "gitUri": BUILD_SOURCE_LATER["gitSource"]},
    )
    token = source_token(source)
    memory = x.memory_mb_of(service.get("availableMemory"), 256)
    cpus = x.cpu_of(service.get("availableCpu"), 1.0)
    if memory > limits["memory_mb"] or cpus > limits["cpus"]:
        raise v.bad("The memory or CPU is more than one function may have on this server.")
    timeout = service.get("timeoutSeconds", 60)
    if not isinstance(timeout, int) or isinstance(timeout, bool) or not 1 <= timeout <= TIMEOUT_MAX:
        raise v.bad(f"timeoutSeconds must be from 1 to {TIMEOUT_MAX}.")
    if service.get("maxInstanceRequestConcurrency", 1) != 1:
        raise v.later(
            "Concurrent requests per copy are not built: maxInstanceRequestConcurrency must be 1."
        )
    if service.get("allTrafficOnLatestRevision", True) is not True:
        raise v.later("Traffic splits between revisions are not built.")
    if service.get("minInstanceCount", 0) != 0:
        raise v.later("Warm instances are not built: minInstanceCount must be 0.")
    if service.get("maxInstanceCount", 1) != 1:
        raise v.later("More than one copy of a function is not built: maxInstanceCount must be 1.")
    if service.get("ingressSettings", "ALLOW_ALL") not in (
        "ALLOW_ALL",
        "INGRESS_SETTINGS_UNSPECIFIED",
    ):
        raise v.later("Only ingress from everywhere is built: internal-only ingress is not built.")
    env = x.env_of(build.get("environmentVariables"), "buildConfig.environmentVariables")
    run_env = x.env_of(service.get("environmentVariables"), "serviceConfig.environmentVariables")
    return {
        "description": v.text_of(body.get("description", ""), "description", 1024),
        "labels": v.labels_of(body.get("labels")),
        "environment": "GEN_2",
        "buildConfig": {
            "runtime": runtime,
            "entryPoint": entry,
            "environmentVariables": env,
            "source": {"storageSource": {"object": token}},
        },
        "serviceConfig": {
            "availableMemory": f"{memory}M",
            "availableCpu": f"{cpus:g}",
            "timeoutSeconds": timeout,
            "maxInstanceCount": 1,
            "minInstanceCount": 0,
            "maxInstanceRequestConcurrency": 1,
            "environmentVariables": run_env,
            "ingressSettings": "ALLOW_ALL",
            "allTrafficOnLatestRevision": True,
        },
    }


def build_body(body: dict[str, Any], fn: GoogleFunctionsSettings) -> dict[str, Any]:
    """The stored shape of a build the client sent. Steps run in order, one after another."""
    v.refuse_fields(body, BUILD_LATER_TOP)
    options = section(body, "options")
    for key, value in options.items():
        if key in BUILD_OPTION_DEFAULTS and value not in BUILD_OPTION_DEFAULTS[key]:
            raise v.later(f"The build option {key} is not built: use its default.")
        if key not in BUILD_OPTION_DEFAULTS:
            raise v.later(f"The build option {key} is not built.")
    for key, sentence in BUILD_SOURCE_LATER.items():
        if key in body:
            raise v.later(sentence)
    token = source_token(section(body, "source"))
    steps = body.get("steps")
    if not isinstance(steps, list) or not 1 <= len(steps) <= BUILD_STEPS_MAX:
        raise v.bad(f"steps is a list of 1 to {BUILD_STEPS_MAX} steps.")
    timeout = v.text_of(body.get("timeout", "600s"), "timeout", 16)
    return {
        "source": {"storageSource": {"object": token}},
        "steps": [_step(step, fn) for step in steps],
        "timeout": timeout,
        "tags": [v.text_of(tag, "A tag", 128) for tag in (body.get("tags") or [])][:64],
    }


def _step(step: Any, fn: GoogleFunctionsSettings) -> dict[str, Any]:
    if not isinstance(step, dict):
        raise v.bad("Each step is an object with a name (its image).")
    if step.get("waitFor") not in (None, [], ["-"]):
        raise v.later("Parallel steps are not built: the steps run one after another.")
    for key in ("secretEnv", "volumes", "automapSubstitutions", "allowFailure", "allowExitCodes"):
        if step.get(key) not in (None, [], False, {}):
            raise v.later(f"The build step field {key} is not built.")
    image = v.text_of(step.get("name"), "A step's name", 255)
    if not x.IMAGE.fullmatch(image):
        raise v.bad("A step's name is a container image, such as alpine:3.20.")
    args = step.get("args") or []
    if not isinstance(args, list) or len(args) > ARGS_MAX:
        raise v.bad(f"A step's args is a list of at most {ARGS_MAX} words.")
    return {
        "name": image,
        "id": v.text_of(step.get("id", ""), "A step's id", 64),
        "entrypoint": v.text_of(step.get("entrypoint", ""), "A step's entrypoint", 512),
        "dir": _dir(step.get("dir", "")),
        "args": [v.text_of(word, "An argument", ARG_MAX) for word in args],
        "env": [v.text_of(item, "A variable", ARG_MAX) for item in (step.get("env") or [])],
    }


def _dir(value: Any) -> str:
    text = v.text_of(value or "", "A step's dir", 255)
    if text.startswith("/") or ".." in text.split("/") or "\x00" in text:
        raise v.bad(
            "A step's dir is a folder inside the source, not an absolute or a parent folder."
        )
    return text
