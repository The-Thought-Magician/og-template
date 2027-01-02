"""Lambda layers over HTTP and the database: publish, read, list, remove, and the checks when a
function names its layer versions.

The key may use every layer name, so it is made with `function_prefix` set to "".
"""

import base64
import io
import json
import zipfile
from collections.abc import AsyncIterator, Iterator
from typing import Any

import pytest
from fastapi import FastAPI

from app.cloud.auth import add_key
from app.cloud.call import Refused
from app.cloud.compute import amazon_layers
from app.cloud.compute.amazon_functions_common import use_settings
from app.cloud.compute.settings_compute import ComputeSettings

from .amazon_functions_support import create_body, lambda_call
from .conftest import SECRET, Aws

ARN = "arn:aws:lambda:us-east-1:000000000000:layer:lib-one"
LAYERS = "/2018-10-31/layers"


@pytest.fixture
def functions_on() -> Iterator[None]:
    use_settings(ComputeSettings.model_validate({"functions_enabled": True}))
    yield None
    use_settings(None)


@pytest.fixture
async def fn_client(aws: Aws, cloud: FastAPI) -> AsyncIterator[Aws]:
    async with cloud.state.sessions.begin() as session:
        await add_key(session, SECRET, None, None, "layer-key", "layer-secret", function_prefix="")
    yield Aws(aws.http, "layer-key", "layer-secret")


def layer_zip(text: bytes = b"LIB = 1") -> str:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as archive:
        archive.writestr("python/lib.py", text)
    return base64.b64encode(buf.getvalue()).decode("ascii")


def publish_body(**extra: Any) -> bytes:
    body: dict[str, Any] = {"Content": {"ZipFile": layer_zip()}} | extra
    return json.dumps(body).encode()


async def publish(client: Aws, name: str = "lib-one", **extra: Any) -> Any:
    return await lambda_call(client, "POST", f"{LAYERS}/{name}/versions", publish_body(**extra))


async def test_a_layer_version_is_published_and_read(fn_client: Aws, functions_on: None) -> None:
    made = await publish(
        fn_client,
        Description="the helpers",
        CompatibleRuntimes=["python3.13"],
        CompatibleArchitectures=["x86_64"],
        LicenseInfo="MIT",
    )
    assert made.status_code == 201
    body = made.json()
    assert body["LayerVersionArn"] == f"{ARN}:1"
    assert body["LayerArn"] == ARN
    assert body["Version"] == 1
    assert body["Description"] == "the helpers"
    assert body["CompatibleRuntimes"] == ["python3.13"]
    assert body["CompatibleArchitectures"] == ["x86_64"]
    assert body["LicenseInfo"] == "MIT"
    assert body["Content"]["CodeSize"] > 0
    assert "Location" not in body["Content"]

    read = await lambda_call(fn_client, "GET", f"{LAYERS}/lib-one/versions/1")
    assert read.status_code == 200
    assert read.json()["LayerVersionArn"] == f"{ARN}:1"


async def test_each_publish_numbers_the_next_version(fn_client: Aws, functions_on: None) -> None:
    first = await publish(fn_client)
    second = await publish(fn_client)
    assert first.json()["Version"] == 1
    assert second.json()["Version"] == 2
    assert second.json()["LayerVersionArn"] == f"{ARN}:2"


async def test_a_minimal_version_has_no_optional_fields(fn_client: Aws, functions_on: None) -> None:
    made = await publish(fn_client)
    assert made.status_code == 201
    for key in ("Description", "CompatibleRuntimes", "CompatibleArchitectures", "LicenseInfo"):
        assert key not in made.json()


async def test_a_publish_needs_a_zip_and_a_name(fn_client: Aws, functions_on: None) -> None:
    no_content = await lambda_call(fn_client, "POST", f"{LAYERS}/lib-one/versions", b"{}")
    assert no_content.status_code == 400
    assert "zip of the layer" in no_content.json()["message"]

    not_text = await lambda_call(
        fn_client,
        "POST",
        f"{LAYERS}/lib-one/versions",
        json.dumps({"Content": {"ZipFile": 7}}).encode(),
    )
    assert not_text.status_code == 400

    not_base64 = await lambda_call(
        fn_client,
        "POST",
        f"{LAYERS}/lib-one/versions",
        json.dumps({"Content": {"ZipFile": "!!! not base64 !!!"}}).encode(),
    )
    assert not_base64.status_code == 400

    not_zip = await lambda_call(
        fn_client,
        "POST",
        f"{LAYERS}/lib-one/versions",
        json.dumps({"Content": {"ZipFile": base64.b64encode(b"plain text").decode()}}).encode(),
    )
    assert not_zip.status_code == 400

    by_arn = await lambda_call(
        fn_client,
        "POST",
        f"{LAYERS}/{ARN}:1/versions",
        publish_body(),
    )
    assert by_arn.status_code == 400
    assert "a name, not a version ARN" in by_arn.json()["message"]

    bad_name = await publish(fn_client, "bad name!")
    assert bad_name.status_code == 400


async def test_a_layer_from_a_bucket_is_refused(fn_client: Aws, functions_on: None) -> None:
    response = await lambda_call(
        fn_client,
        "POST",
        f"{LAYERS}/lib-one/versions",
        json.dumps({"Content": {"S3Bucket": "b", "S3Key": "k"}}).encode(),
    )
    assert response.status_code == 400
    assert "not served on this machine" in response.json()["message"]


@pytest.mark.parametrize(
    "extra",
    [
        {"CompatibleRuntimes": "python3.13"},
        {"CompatibleRuntimes": ["python3.13"] * 16},
        {"CompatibleRuntimes": ["Python 3"]},
        {"CompatibleArchitectures": ["x86_64", "arm64", "x86_64"]},
        {"CompatibleArchitectures": ["ppc"]},
        {"Description": "x" * 257},
        {"Description": 5},
        {"LicenseInfo": "x" * 513},
        {"LicenseInfo": ["MIT"]},
    ],
)
async def test_a_layer_field_out_of_its_limits_is_refused(
    fn_client: Aws, functions_on: None, extra: dict[str, Any]
) -> None:
    response = await publish(fn_client, **extra)
    assert response.status_code == 400
    assert response.headers["x-amzn-errortype"] == "InvalidParameterValueException"


async def test_a_version_number_must_be_a_whole_number(fn_client: Aws, functions_on: None) -> None:
    await publish(fn_client)
    for number in ("0", "x"):
        response = await lambda_call(fn_client, "GET", f"{LAYERS}/lib-one/versions/{number}")
        assert response.status_code == 400, number


async def test_a_missing_version_or_layer_is_not_found(fn_client: Aws, functions_on: None) -> None:
    await publish(fn_client)
    missing = await lambda_call(fn_client, "GET", f"{LAYERS}/lib-one/versions/9")
    assert missing.status_code == 404
    assert missing.headers["x-amzn-errortype"] == "ResourceNotFoundException"
    no_layer = await lambda_call(fn_client, "GET", f"{LAYERS}/nothing-here/versions")
    assert no_layer.status_code == 404
    gone = await lambda_call(fn_client, "DELETE", f"{LAYERS}/lib-one/versions/9")
    assert gone.status_code == 404


async def test_a_layer_of_another_region_or_account_is_not_found(
    fn_client: Aws, functions_on: None
) -> None:
    other_region = "arn:aws:lambda:eu-west-1:000000000000:layer:lib-one"
    response = await lambda_call(fn_client, "GET", f"{LAYERS}/{other_region}/versions")
    assert response.status_code == 404
    assert "Layer not found" in response.json()["message"]
    other_account = "arn:aws:lambda:us-east-1:111111111111:layer:lib-one"
    response = await lambda_call(fn_client, "GET", f"{LAYERS}/{other_account}/versions")
    assert response.status_code == 404


async def test_a_version_is_listed_newest_first_and_filtered(
    fn_client: Aws, functions_on: None
) -> None:
    await publish(fn_client, CompatibleRuntimes=["python3.12"])
    await publish(fn_client, CompatibleRuntimes=["python3.13"], CompatibleArchitectures=["arm64"])
    await publish(fn_client, CompatibleArchitectures=["x86_64"])

    listed = await lambda_call(fn_client, "GET", f"{LAYERS}/lib-one/versions")
    assert [v["Version"] for v in listed.json()["LayerVersions"]] == [3, 2, 1]

    by_runtime = await lambda_call(
        fn_client, "GET", f"{LAYERS}/lib-one/versions?CompatibleRuntime=python3.13"
    )
    assert [v["Version"] for v in by_runtime.json()["LayerVersions"]] == [2]

    by_arch = await lambda_call(
        fn_client, "GET", f"{LAYERS}/lib-one/versions?CompatibleArchitecture=x86_64"
    )
    assert [v["Version"] for v in by_arch.json()["LayerVersions"]] == [3]


async def test_layer_versions_are_paged(fn_client: Aws, functions_on: None) -> None:
    for _ in range(3):
        await publish(fn_client)
    first = await lambda_call(fn_client, "GET", f"{LAYERS}/lib-one/versions?MaxItems=2")
    assert [v["Version"] for v in first.json()["LayerVersions"]] == [3, 2]
    marker = first.json()["NextMarker"]
    second = await lambda_call(
        fn_client, "GET", f"{LAYERS}/lib-one/versions?MaxItems=2&Marker={marker}"
    )
    assert [v["Version"] for v in second.json()["LayerVersions"]] == [1]
    assert "NextMarker" not in second.json()


async def test_the_layers_are_listed_with_their_newest_matching_version(
    fn_client: Aws, functions_on: None
) -> None:
    await publish(fn_client, "alpha", CompatibleRuntimes=["python3.12"])
    await publish(fn_client, "alpha", CompatibleRuntimes=["python3.13"])
    await publish(fn_client, "beta")
    await publish(fn_client, "gamma", CompatibleRuntimes=["python3.12"])

    listed = await lambda_call(fn_client, "GET", LAYERS)
    names = [entry["LayerName"] for entry in listed.json()["Layers"]]
    assert names == ["alpha", "beta", "gamma"]
    alpha = listed.json()["Layers"][0]
    assert alpha["LatestMatchingVersion"]["Version"] == 2
    assert alpha["LayerArn"].endswith(":layer:alpha")

    matching = await lambda_call(fn_client, "GET", f"{LAYERS}?CompatibleRuntime=python3.12")
    assert [entry["LayerName"] for entry in matching.json()["Layers"]] == ["alpha", "gamma"]
    assert matching.json()["Layers"][0]["LatestMatchingVersion"]["Version"] == 1

    paged = await lambda_call(fn_client, "GET", f"{LAYERS}?MaxItems=1")
    assert [entry["LayerName"] for entry in paged.json()["Layers"]] == ["alpha"]
    assert paged.json()["NextMarker"]


async def test_a_layer_version_is_found_by_its_arn(fn_client: Aws, functions_on: None) -> None:
    await publish(fn_client)
    found = await lambda_call(fn_client, "GET", f"{LAYERS}?find=LayerVersion&Arn={ARN}:1")
    assert found.status_code == 200
    assert found.json()["Version"] == 1

    no_arn = await lambda_call(fn_client, "GET", f"{LAYERS}?find=LayerVersion")
    assert no_arn.status_code == 400

    gone = await lambda_call(fn_client, "GET", f"{LAYERS}?find=LayerVersion&Arn={ARN}:9")
    assert gone.status_code == 404

    malformed = await lambda_call(fn_client, "GET", f"{LAYERS}?find=LayerVersion&Arn={ARN}")
    assert malformed.status_code == 400


async def test_a_removed_version_is_hidden_but_its_number_is_kept(
    fn_client: Aws, functions_on: None
) -> None:
    await publish(fn_client)
    await publish(fn_client)
    removed = await lambda_call(fn_client, "DELETE", f"{LAYERS}/lib-one/versions/2")
    assert removed.status_code == 204
    assert (await lambda_call(fn_client, "GET", f"{LAYERS}/lib-one/versions/2")).status_code == 404
    listed = await lambda_call(fn_client, "GET", f"{LAYERS}/lib-one/versions")
    assert [v["Version"] for v in listed.json()["LayerVersions"]] == [1]
    again = await publish(fn_client)
    assert again.json()["Version"] == 3


async def test_a_function_uses_layer_versions_it_can_see(
    fn_client: Aws, functions_on: None
) -> None:
    await publish(fn_client)
    await publish(fn_client)
    body = json.loads(create_body("uses-layer"))
    body["Layers"] = [f"{ARN}:2"]
    made = await lambda_call(fn_client, "POST", "/2015-03-31/functions", json.dumps(body).encode())
    assert made.status_code == 201
    assert made.json()["Layers"][0]["Arn"] == f"{ARN}:2"
    assert made.json()["Layers"][0]["CodeSize"] > 0


async def test_a_function_layer_list_is_checked(fn_client: Aws, functions_on: None) -> None:
    await publish(fn_client)
    cases: list[Any] = [
        "not-a-list",
        [f"{ARN}:1", f"{ARN}:1"],
        [f"{ARN}:9"],
        [f"{ARN}"],
        ["lib-one"],
        ["arn:aws:lambda:eu-west-1:000000000000:layer:lib-one:1"],
        [1],
        [f"{ARN}:1"] * 6,
    ]
    for given in cases:
        body = json.loads(create_body("bad-layers"))
        body["Layers"] = given
        response = await lambda_call(
            fn_client, "POST", "/2015-03-31/functions", json.dumps(body).encode()
        )
        assert response.status_code == 400, given


async def test_a_key_sees_and_uses_only_the_layers_of_its_prefix(
    cloud: FastAPI, aws: Aws, fn_client: Aws, functions_on: None
) -> None:
    await publish(fn_client)
    async with cloud.state.sessions.begin() as session:
        await add_key(session, SECRET, None, None, "app-key", "app-secret", function_prefix="app-")
    limited = Aws(aws.http, "app-key", "app-secret")
    assert (await lambda_call(limited, "GET", LAYERS)).json()["Layers"] == []
    body = json.loads(create_body("app-uses"))
    body["Layers"] = [f"{ARN}:1"]
    response = await lambda_call(
        limited, "POST", "/2015-03-31/functions", json.dumps(body).encode()
    )
    assert response.status_code == 400
    assert "may not use that layer name" in response.json()["message"]


async def test_an_image_function_cannot_take_layers(fn_client: Aws, functions_on: None) -> None:
    await publish(fn_client)
    body = json.loads(create_body("image-layers"))
    body["PackageType"] = "Image"
    del body["Runtime"], body["Handler"]
    body["Code"] = {"ImageUri": "registry.example/app:1"}
    body["Layers"] = [f"{ARN}:1"]
    response = await lambda_call(
        fn_client, "POST", "/2015-03-31/functions", json.dumps(body).encode()
    )
    assert response.status_code == 400
    assert "only with zip packages" in response.json()["message"]


async def test_a_removed_version_still_loads_for_the_function_that_uses_it(
    cloud: FastAPI, fn_client: Aws, functions_on: None
) -> None:
    await publish(fn_client)
    await lambda_call(fn_client, "DELETE", f"{LAYERS}/lib-one/versions/1")
    config = {"layers": [{"arn": f"{ARN}:1", "size": 1, "sha256": "a"}]}
    async with cloud.state.sessions.begin() as session:
        loaded = await amazon_layers.load(session, config)
        assert len(loaded) == 1
        assert loaded[0][0]
        with pytest.raises(Refused, match="does not exist"):
            await amazon_layers.load(
                session, {"layers": [{"arn": f"{ARN}:4", "size": 1, "sha256": "a"}]}
            )
