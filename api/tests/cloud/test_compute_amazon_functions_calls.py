"""Lambda functions over HTTP: create, read, change the code and the settings, publish, list, and
delete, with the refusals of each. The key may use every function name, so it is made with
`function_prefix` set to "".
"""

import base64
import io
import json
import zipfile
from collections.abc import AsyncIterator, Iterator
from typing import Any, cast

import pytest
from fastapi import FastAPI

from app.cloud.auth import add_key
from app.cloud.compute.amazon_functions_common import use_settings
from app.cloud.compute.amazon_functions_run import Runtime, set_runtime
from app.cloud.compute.settings_compute import ComputeSettings

from .amazon_functions_support import create_body, lambda_call
from .conftest import SECRET, Aws

FUNCTIONS = "/2015-03-31/functions"


class ForgetRuntime:
    """Only records the functions whose warm boxes are forgotten, and whose images are removed."""

    def __init__(self) -> None:
        self.forgotten: list[str] = []
        self.images_removed: list[str] = []

    async def forget(self, name: str) -> None:
        self.forgotten.append(name)

    async def remove_images(self, name: str) -> None:
        self.images_removed.append(name)


@pytest.fixture
def functions_on() -> Iterator[None]:
    use_settings(ComputeSettings.model_validate({"functions_enabled": True}))
    yield None
    use_settings(None)


@pytest.fixture
async def fn_client(aws: Aws, cloud: FastAPI) -> AsyncIterator[Aws]:
    async with cloud.state.sessions.begin() as session:
        await add_key(session, SECRET, None, None, "calls-key", "calls-secret", function_prefix="")
    yield Aws(aws.http, "calls-key", "calls-secret")


def zip_text(text: bytes = b"def handler(event, context):\n    return 1\n") -> str:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as archive:
        archive.writestr("app.py", text)
    return base64.b64encode(buf.getvalue()).decode("ascii")


async def make(client: Aws, name: str, **extra: Any) -> Any:
    body = json.loads(create_body(name)) | extra
    return await lambda_call(client, "POST", FUNCTIONS, json.dumps(body).encode())


async def put(client: Aws, path: str, **body: Any) -> Any:
    return await lambda_call(client, "PUT", path, json.dumps(body).encode())


async def publish(client: Aws, name: str, note: str) -> str:
    response = await lambda_call(
        client, "POST", f"{FUNCTIONS}/{name}/versions", json.dumps({"Description": note}).encode()
    )
    assert response.status_code == 201
    return str(response.json()["Version"])


async def test_a_function_is_made_with_tags_and_published_at_once(
    fn_client: Aws, functions_on: None
) -> None:
    made = await make(fn_client, "tagged-one", Publish=True, Tags={"team": "ops"})
    assert made.status_code == 201
    assert made.json()["Version"] == "1"
    read = await lambda_call(fn_client, "GET", f"{FUNCTIONS}/tagged-one")
    assert read.json()["Tags"] == {"team": "ops"}
    assert read.status_code == 200


async def test_a_zip_function_cannot_be_made_with_an_image_link(
    fn_client: Aws, functions_on: None
) -> None:
    body = json.loads(create_body("zip-image"))
    body["Code"] = {"ImageUri": "registry.example/app:1"}
    response = await lambda_call(fn_client, "POST", FUNCTIONS, json.dumps(body).encode())
    assert response.status_code == 400


async def test_an_image_function_is_made_from_its_image_link(
    fn_client: Aws, functions_on: None
) -> None:
    body = json.loads(create_body("image-one"))
    del body["Runtime"], body["Handler"]
    body["PackageType"] = "Image"
    body["Code"] = {"ImageUri": "registry.example/app:2"}
    made = await lambda_call(fn_client, "POST", FUNCTIONS, json.dumps(body).encode())
    assert made.status_code == 201
    assert made.json()["PackageType"] == "Image"
    read = await lambda_call(fn_client, "GET", f"{FUNCTIONS}/image-one")
    assert read.json()["Code"]["ImageUri"] == "registry.example/app:2"


async def test_an_arm_function_is_refused_as_another_architecture(
    fn_client: Aws, functions_on: None
) -> None:
    response = await make(fn_client, "arm-one", Architectures=["arm64"])
    assert response.status_code == 400
    assert "not served on this machine" in response.json()["message"]


async def test_a_code_from_a_bucket_is_refused(fn_client: Aws, functions_on: None) -> None:
    await make(fn_client, "bucket-one")
    response = await lambda_call(
        fn_client,
        "PUT",
        f"{FUNCTIONS}/bucket-one/code",
        json.dumps({"S3Bucket": "b", "S3Key": "k"}).encode(),
    )
    assert response.status_code == 400


async def test_the_configuration_is_read_for_a_version(fn_client: Aws, functions_on: None) -> None:
    await make(fn_client, "versioned")
    version = await publish(fn_client, "versioned", "first")
    read = await lambda_call(fn_client, "GET", f"{FUNCTIONS}/versioned/configuration")
    assert read.json()["Version"] == "$LATEST"
    by_number = await lambda_call(
        fn_client, "GET", f"{FUNCTIONS}/versioned/configuration?Qualifier={version}"
    )
    assert by_number.status_code == 200
    assert by_number.json()["Version"] == version
    by_get = await lambda_call(fn_client, "GET", f"{FUNCTIONS}/versioned?Qualifier={version}")
    assert by_get.json()["Configuration"]["Version"] == version


async def test_a_reserved_concurrency_shows_on_the_function(
    fn_client: Aws, functions_on: None
) -> None:
    await make(fn_client, "reserved-one")
    await lambda_call(
        fn_client,
        "PUT",
        "/2017-10-31/functions/reserved-one/concurrency",
        json.dumps({"ReservedConcurrentExecutions": 1}).encode(),
    )
    read = await lambda_call(fn_client, "GET", f"{FUNCTIONS}/reserved-one")
    assert read.json()["Concurrency"] == {"ReservedConcurrentExecutions": 1}


async def test_the_code_is_changed_and_a_dry_run_keeps_it(
    fn_client: Aws, functions_on: None
) -> None:
    await make(fn_client, "code-one")
    before = (await lambda_call(fn_client, "GET", f"{FUNCTIONS}/code-one/configuration")).json()
    dry = await lambda_call(
        fn_client,
        "PUT",
        f"{FUNCTIONS}/code-one/code",
        json.dumps(
            {"ZipFile": zip_text(b"def handler(e, c):\n    return 2\n"), "DryRun": True}
        ).encode(),
    )
    assert dry.status_code == 200
    assert dry.json()["RevisionId"] == before["RevisionId"]

    changed = await lambda_call(
        fn_client,
        "PUT",
        f"{FUNCTIONS}/code-one/code",
        json.dumps({"ZipFile": zip_text(b"def handler(e, c):\n    return 3\n")}).encode(),
    )
    assert changed.status_code == 200
    assert changed.json()["RevisionId"] != before["RevisionId"]


async def test_the_code_can_be_published_with_the_change(
    fn_client: Aws, functions_on: None
) -> None:
    await make(fn_client, "code-pub")
    response = await lambda_call(
        fn_client,
        "PUT",
        f"{FUNCTIONS}/code-pub/code",
        json.dumps({"ZipFile": zip_text(b"x = 1\n"), "Publish": True}).encode(),
    )
    assert response.status_code == 200
    assert response.json()["Version"] == "1"


async def test_a_code_change_with_a_stale_revision_is_refused(
    fn_client: Aws, functions_on: None
) -> None:
    await make(fn_client, "stale-code")
    response = await lambda_call(
        fn_client,
        "PUT",
        f"{FUNCTIONS}/stale-code/code",
        json.dumps({"ZipFile": zip_text(), "RevisionId": "old"}).encode(),
    )
    assert response.status_code == 412
    assert response.headers["x-amzn-errortype"] == "PreconditionFailedException"


async def test_an_image_link_cannot_replace_the_code_of_a_zip_function(
    fn_client: Aws, functions_on: None
) -> None:
    await make(fn_client, "zip-only")
    response = await lambda_call(
        fn_client,
        "PUT",
        f"{FUNCTIONS}/zip-only/code",
        json.dumps({"ImageUri": "registry.example/app:3"}).encode(),
    )
    assert response.status_code == 400


async def test_the_settings_are_changed_and_a_stale_revision_is_refused(
    fn_client: Aws, functions_on: None
) -> None:
    await make(fn_client, "settings-one")
    changed = await put(fn_client, f"{FUNCTIONS}/settings-one/configuration", Timeout=9)
    assert changed.status_code == 200
    assert changed.json()["Timeout"] == 9
    stale = await put(
        fn_client, f"{FUNCTIONS}/settings-one/configuration", RevisionId="old", Timeout=10
    )
    assert stale.status_code == 412


async def test_a_settings_change_can_replace_the_layers(fn_client: Aws, functions_on: None) -> None:
    await make(fn_client, "layers-set")
    response = await put(fn_client, f"{FUNCTIONS}/layers-set/configuration", Layers=[])
    assert response.status_code == 200
    assert response.json()["Layers"] == []


async def test_a_version_is_published_once_for_an_unchanged_code(
    fn_client: Aws, functions_on: None
) -> None:
    await make(fn_client, "same-one")
    first = await publish(fn_client, "same-one", "note")
    again = await publish(fn_client, "same-one", "note")
    assert first == again


async def test_a_publish_with_a_wrong_code_hash_or_a_bucket_is_refused(
    fn_client: Aws, functions_on: None
) -> None:
    await make(fn_client, "hash-one")
    wrong = await lambda_call(
        fn_client,
        "POST",
        f"{FUNCTIONS}/hash-one/versions",
        json.dumps({"CodeSha256": "not-the-hash"}).encode(),
    )
    assert wrong.status_code == 400
    assert "CodeSha256" in wrong.json()["message"]
    bucket = await lambda_call(
        fn_client,
        "POST",
        f"{FUNCTIONS}/hash-one/versions",
        json.dumps({"PublishTo": "INFRASTRUCTURE"}).encode(),
    )
    assert bucket.status_code == 400


async def test_the_versions_of_a_function_are_listed_in_pages(
    fn_client: Aws, functions_on: None
) -> None:
    await make(fn_client, "listed-one")
    for note in ("a", "b", "c"):
        await publish(fn_client, "listed-one", note)
    listed = await lambda_call(fn_client, "GET", f"{FUNCTIONS}/listed-one/versions")
    numbers = [v["Version"] for v in listed.json()["Versions"]]
    assert numbers == ["$LATEST", "1", "2", "3"]
    page = await lambda_call(fn_client, "GET", f"{FUNCTIONS}/listed-one/versions?MaxItems=2")
    assert len(page.json()["Versions"]) == 2
    assert page.json()["NextMarker"]


async def test_every_function_and_version_is_listed(fn_client: Aws, functions_on: None) -> None:
    await make(fn_client, "all-one")
    await make(fn_client, "all-two")
    await publish(fn_client, "all-one", "v")
    plain = await lambda_call(fn_client, "GET", FUNCTIONS)
    assert [f["FunctionName"] for f in plain.json()["Functions"]] == ["all-one", "all-two"]
    everything = await lambda_call(fn_client, "GET", f"{FUNCTIONS}?FunctionVersion=ALL")
    pairs = [(f["FunctionName"], f["Version"]) for f in everything.json()["Functions"]]
    assert pairs == [("all-one", "$LATEST"), ("all-one", "1"), ("all-two", "$LATEST")]


async def test_a_master_region_list_is_refused(fn_client: Aws, functions_on: None) -> None:
    response = await lambda_call(fn_client, "GET", f"{FUNCTIONS}?MasterRegion=us-east-1")
    assert response.status_code == 400


async def test_a_version_is_deleted_unless_an_alias_points_at_it(
    fn_client: Aws, functions_on: None
) -> None:
    await make(fn_client, "drop-one")
    first = await publish(fn_client, "drop-one", "one")
    await publish(fn_client, "drop-one", "two")
    await lambda_call(
        fn_client,
        "POST",
        f"{FUNCTIONS}/drop-one/aliases",
        json.dumps({"Name": "live", "FunctionVersion": first}).encode(),
    )
    pointed = await lambda_call(fn_client, "DELETE", f"{FUNCTIONS}/drop-one?Qualifier={first}")
    assert pointed.status_code == 409
    second = "2"
    gone = await lambda_call(fn_client, "DELETE", f"{FUNCTIONS}/drop-one?Qualifier={second}")
    assert gone.status_code == 204
    missing = await lambda_call(fn_client, "DELETE", f"{FUNCTIONS}/drop-one?Qualifier=7")
    assert missing.status_code == 404


async def test_a_function_is_not_deleted_by_an_alias_name(
    fn_client: Aws, functions_on: None
) -> None:
    await make(fn_client, "alias-qual")
    response = await lambda_call(fn_client, "DELETE", f"{FUNCTIONS}/alias-qual?Qualifier=live")
    assert response.status_code == 400
    assert "delete the alias" in response.json()["message"]


async def test_a_function_is_deleted_with_its_latest_version(
    fn_client: Aws, functions_on: None
) -> None:
    await make(fn_client, "latest-drop")
    gone = await lambda_call(fn_client, "DELETE", f"{FUNCTIONS}/latest-drop?Qualifier=$LATEST")
    assert gone.status_code == 204
    assert (await lambda_call(fn_client, "GET", f"{FUNCTIONS}/latest-drop")).status_code == 404


async def test_a_settings_change_forgets_the_warm_boxes_of_the_function(
    fn_client: Aws, functions_on: None
) -> None:
    await make(fn_client, "warm-one")
    runtime = ForgetRuntime()
    set_runtime(cast(Runtime, runtime))
    try:
        response = await put(fn_client, f"{FUNCTIONS}/warm-one/configuration", Timeout=5)
    finally:
        set_runtime(None)
    assert response.status_code == 200
    assert runtime.forgotten == ["warm-one"]


async def test_deleting_a_function_removes_the_images_built_for_it(
    fn_client: Aws, functions_on: None
) -> None:
    await make(fn_client, "gone-img")
    runtime = ForgetRuntime()
    set_runtime(cast(Runtime, runtime))
    try:
        gone = await lambda_call(fn_client, "DELETE", f"{FUNCTIONS}/gone-img")
    finally:
        set_runtime(None)
    assert gone.status_code == 204
    assert runtime.images_removed == ["gone-img"]


async def test_a_function_name_that_exists_is_a_conflict(
    fn_client: Aws, functions_on: None
) -> None:
    await make(fn_client, "taken-name")
    again = await lambda_call(fn_client, "POST", FUNCTIONS, create_body("taken-name"))
    assert again.status_code == 409


async def test_an_image_function_takes_a_new_image_link(fn_client: Aws, functions_on: None) -> None:
    body = json.loads(create_body("image-two"))
    del body["Runtime"], body["Handler"]
    body["PackageType"] = "Image"
    body["Code"] = {"ImageUri": "registry.example/app:4"}
    await lambda_call(fn_client, "POST", FUNCTIONS, json.dumps(body).encode())
    response = await lambda_call(
        fn_client,
        "PUT",
        f"{FUNCTIONS}/image-two/code",
        json.dumps({"ImageUri": "registry.example/app:5"}).encode(),
    )
    assert response.status_code == 200
    read = await lambda_call(fn_client, "GET", f"{FUNCTIONS}/image-two")
    assert read.json()["Code"]["ImageUri"] == "registry.example/app:5"


async def test_a_version_takes_the_description_of_the_function_when_none_is_given(
    fn_client: Aws, functions_on: None
) -> None:
    await make(fn_client, "described", Description="from the settings")
    response = await lambda_call(fn_client, "POST", f"{FUNCTIONS}/described/versions", b"{}")
    assert response.status_code == 201
    assert response.json()["Description"] == "from the settings"


async def test_functions_are_listed_only_for_the_prefix_of_the_key(
    cloud: FastAPI, aws: Aws, fn_client: Aws, functions_on: None
) -> None:
    await make(fn_client, "app-one")
    await make(fn_client, "other-one")
    async with cloud.state.sessions.begin() as session:
        await add_key(
            session, SECRET, None, None, "app-calls", "app-calls-secret", function_prefix="app-"
        )
    limited = Aws(aws.http, "app-calls", "app-calls-secret")
    listed = await lambda_call(limited, "GET", FUNCTIONS)
    assert [f["FunctionName"] for f in listed.json()["Functions"]] == ["app-one"]


async def test_functions_are_listed_in_pages(fn_client: Aws, functions_on: None) -> None:
    for name in ("page-a", "page-b", "page-c"):
        await make(fn_client, name)
    first = await lambda_call(fn_client, "GET", f"{FUNCTIONS}?MaxItems=2")
    assert [f["FunctionName"] for f in first.json()["Functions"]] == ["page-a", "page-b"]
    marker = first.json()["NextMarker"]
    second = await lambda_call(fn_client, "GET", f"{FUNCTIONS}?MaxItems=2&Marker={marker}")
    assert [f["FunctionName"] for f in second.json()["Functions"]] == ["page-c"]


async def test_a_body_that_is_not_a_json_object_is_refused(
    fn_client: Aws, functions_on: None
) -> None:
    for raw in (b"[1, 2]", b"not json"):
        response = await lambda_call(fn_client, "POST", FUNCTIONS, raw)
        assert response.status_code == 400
        assert response.headers["x-amzn-errortype"] == "InvalidRequestContentException"


async def test_a_name_and_a_qualifier_in_the_path_are_checked(
    fn_client: Aws, functions_on: None
) -> None:
    bad_name = await lambda_call(fn_client, "GET", f"{FUNCTIONS}/bad.name")
    assert bad_name.status_code == 400
    bad_qualifier = await lambda_call(fn_client, "GET", f"{FUNCTIONS}/named:bad%24qualifier")
    assert bad_qualifier.status_code == 400


async def test_a_tag_key_is_at_most_128_characters(fn_client: Aws, functions_on: None) -> None:
    response = await make(fn_client, "tag-long", Tags={"k" * 129: "v"})
    assert response.status_code == 400
    assert "128 characters" in response.json()["message"]


async def test_an_unknown_qualifier_of_a_function_is_not_found(
    fn_client: Aws, functions_on: None
) -> None:
    await make(fn_client, "qual-missing")
    response = await lambda_call(fn_client, "GET", f"{FUNCTIONS}/qual-missing?Qualifier=nope")
    assert response.status_code == 404


async def test_a_path_that_is_not_a_lambda_call_is_not_found(
    fn_client: Aws, functions_on: None
) -> None:
    response = await lambda_call(fn_client, "GET", "/2015-03-31/nothing-here")
    assert response.status_code == 404
    assert "does not exist in Lambda's API" in response.json()["message"]
