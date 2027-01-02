"""Cloud Functions and Cloud Build, without a database: names, limits, the checks of a function and
a build, and the routes."""

import json

import pytest

from app.cloud.call import Refused
from app.cloud.compute import google_functions as router
from app.cloud.compute import google_functions_spec as spec
from app.cloud.compute import google_functions_values as x
from app.cloud.compute.settings_google_functions import GoogleFunctionsSettings

TOKEN = "a" * 32
LIMITS = {"memory_mb": 2048, "cpus": 2.0}


def settings() -> GoogleFunctionsSettings:
    return GoogleFunctionsSettings(google_functions_runtimes={"python312": "python:3.12-slim"})


def function(**edits: object) -> dict:
    body: dict = {
        "buildConfig": {
            "runtime": "python312",
            "entryPoint": "hello",
            "source": {"storageSource": {"object": TOKEN}},
        },
        "serviceConfig": {"availableMemory": "256M", "timeoutSeconds": 60},
    }
    body.update(edits)
    return body


def test_parts_of_splits_name_and_verb() -> None:
    segments, verb = x.parts_of("/v2/projects/p/locations/l/functions/f:generateDownloadUrl")
    assert segments == ["v2", "projects", "p", "locations", "l", "functions", "f"]
    assert verb == "generateDownloadUrl"


def test_parts_of_keeps_an_encoded_slash_inside_one_name() -> None:
    segments, verb = x.parts_of("/v2/projects/p/locations/l/functions/a%2Fb")
    assert segments[-1] == "a/b"
    assert verb == ""
    assert x.FUNCTION_ID.fullmatch(segments[-1]) is None


@pytest.mark.parametrize("name", ["abcd", "f-1-x", "a" * 63])
def test_function_ids_that_are_allowed(name: str) -> None:
    assert x.function_id_of(name) == name


@pytest.mark.parametrize("name", ["abc", "Abcd", "1abc", "a_bcd", "a" * 64, "ab/cd", "ab cd"])
def test_function_ids_that_are_refused(name: str) -> None:
    with pytest.raises(Refused):
        x.function_id_of(name)


@pytest.mark.parametrize(
    ("value", "mb"),
    [("256M", 256), ("512Mi", 512), ("1G", 1024), ("2Gi", 2048), (None, 256), ("", 256)],
)
def test_memory_is_read_in_megabytes(value: str | None, mb: int) -> None:
    assert x.memory_mb_of(value, 256) == mb


@pytest.mark.parametrize("value", ["1.5G", "256", 256, "big"])
def test_memory_that_is_refused(value: object) -> None:
    with pytest.raises(Refused):
        x.memory_mb_of(value, 256)


def test_cpu_is_a_count_up_to_two() -> None:
    assert x.cpu_of("0.5", 1.0) == 0.5
    assert x.cpu_of(None, 1.0) == 1.0
    for bad in ("3", "0", "x", 1):
        with pytest.raises(Refused):
            x.cpu_of(bad, 1.0)


def test_environment_names_and_count() -> None:
    assert x.env_of({"A_1": "v"}, "env") == {"A_1": "v"}
    with pytest.raises(Refused):
        x.env_of({"1A": "v"}, "env")
    with pytest.raises(Refused):
        x.env_of({f"K{i}": "v" for i in range(65)}, "env")
    with pytest.raises(Refused):
        x.env_of({"A": "v" * 4097}, "env")


def test_visibility_by_prefix() -> None:
    assert x.may_see("fn-", "fn-one")
    assert not x.may_see("fn-", "other")
    assert not x.may_see(None, "fn-one")
    assert x.may_see("", "anything")
    assert x.may_see("p-", "", "p-")
    assert not x.may_see("p-", "", "q-")


def test_function_body_is_stored_in_its_shape() -> None:
    stored = spec.function_body(function(labels={"team": "a"}), LIMITS, settings())
    assert stored["environment"] == "GEN_2"
    assert stored["serviceConfig"]["availableMemory"] == "256M"
    assert stored["serviceConfig"]["maxInstanceCount"] == 1
    assert stored["buildConfig"]["source"] == {"storageSource": {"object": TOKEN}}


@pytest.mark.parametrize(
    ("edits", "words"),
    [
        ({"environment": "GEN_1"}, "1st gen"),
        ({"eventTrigger": {"eventType": "x"}}, "Event triggers"),
        ({"kmsKeyName": "k"}, "Customer keys"),
        (
            {
                "buildConfig": {
                    "runtime": "ruby3",
                    "entryPoint": "h",
                    "source": {"storageSource": {"object": TOKEN}},
                }
            },
            "no image",
        ),
        (
            {
                "buildConfig": {
                    "runtime": "python312",
                    "entryPoint": "",
                    "source": {"storageSource": {"object": TOKEN}},
                }
            },
            "entryPoint",
        ),
        (
            {
                "buildConfig": {
                    "runtime": "python312",
                    "entryPoint": "h",
                    "source": {"gitUri": "https://x"},
                }
            },
            "Git address",
        ),
        (
            {
                "buildConfig": {
                    "runtime": "python312",
                    "entryPoint": "h",
                    "source": {"storageSource": {"object": TOKEN}},
                    "serviceAccount": "a",
                }
            },
            "Build service accounts",
        ),
        ({"serviceConfig": {"availableMemory": "256M", "secretVolumes": [{}]}}, "Secret volumes"),
        ({"serviceConfig": {"availableMemory": "9G"}}, "more than one function"),
        ({"serviceConfig": {"maxInstanceCount": 2}}, "More than one copy"),
        ({"serviceConfig": {"minInstanceCount": 1}}, "Warm instances"),
        ({"serviceConfig": {"timeoutSeconds": 0}}, "timeoutSeconds"),
        ({"serviceConfig": {"ingressSettings": "ALLOW_INTERNAL_ONLY"}}, "internal-only"),
        ({"serviceConfig": {"maxInstanceRequestConcurrency": 5}}, "Concurrent"),
        ({"serviceConfig": {"allTrafficOnLatestRevision": False}}, "Traffic splits"),
        (
            {
                "buildConfig": {
                    "runtime": "python312",
                    "entryPoint": "h",
                    "source": {"storageSource": {"object": "../x"}},
                }
            },
            "not found",
        ),
    ],
)
def test_function_body_refusals(edits: dict, words: str) -> None:
    body = function(**edits)
    with pytest.raises(Refused) as refused:
        spec.function_body(body, LIMITS, settings())
    assert words.lower() in refused.value.message.lower()


def test_build_body_is_stored_and_steps_are_checked() -> None:
    body = {
        "source": {"storageSource": {"bucket": "", "object": TOKEN}},
        "steps": [{"name": "alpine:3.20", "args": ["echo", "hi"], "dir": "sub"}],
        "timeout": "600s",
    }
    stored = spec.build_body(body, settings())
    assert stored["steps"][0]["name"] == "alpine:3.20"
    assert stored["steps"][0]["args"] == ["echo", "hi"]


@pytest.mark.parametrize(
    ("edits", "words"),
    [
        ({"steps": []}, "steps"),
        ({"steps": [{"name": "alpine", "waitFor": ["x"]}]}, "Parallel"),
        ({"steps": [{"name": "alpine", "dir": "../up"}]}, "dir"),
        ({"steps": [{"name": "bad image!"}]}, "container image"),
        ({"steps": ["x"]}, "object"),
        ({"steps": [{"name": "alpine", "volumes": [{}]}]}, "volumes"),
        ({"steps": [{"name": "alpine"}], "substitutions": {"A": "b"}}, "Substitutions"),
        ({"steps": [{"name": "alpine"}], "options": {"machineType": "E2_MEDIUM"}}, "machineType"),
        ({"steps": [{"name": "alpine"}], "options": {"pool": {}}}, "pool"),
        ({"steps": [{"name": "alpine"}], "gitSource": {}}, "Git"),
    ],
)
def test_build_body_refusals(edits: dict, words: str) -> None:
    body = {"source": {"storageSource": {"object": TOKEN}}, "steps": [{"name": "alpine:3.20"}]}
    body.update(edits)
    with pytest.raises(Refused) as refused:
        spec.build_body(body, settings())
    assert words.lower() in refused.value.message.lower()


def test_claims_are_exact() -> None:
    assert router.matches("/v2/projects/p/locations/l/functions", "", {})
    assert router.matches("/v2/projects/p/locations/l/operations/abc", "", {})
    assert router.matches("/v2/projects/p/locations/l/runtimes", "", {})
    assert router.matches("/v1/projects/p/builds", "", {})
    assert router.matches("/v1/projects/p/locations/l/builds/x:cancel", "", {})
    assert router.matches("/v1/projects/p/locations/l/operations/x", "", {})
    assert router.matches("/google/functions/uploads/" + TOKEN, "", {})
    assert not router.matches("/v2/projects/p/locations/l/queues", "", {})
    assert not router.matches("/v1/projects/p/topics", "", {})
    assert not router.matches("/google/functions/uploads/short", "", {})


def test_render_is_the_cloud_error_shape() -> None:
    response = router.render(Refused("NOT_FOUND", "gone", 404), "rid")
    assert response.status_code == 404
    assert json.loads(bytes(response.body)) == {
        "error": {"code": 404, "message": "gone", "status": "NOT_FOUND"}
    }
