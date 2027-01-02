"""Lambda layers: names and ARNs, the package rule, and the merge of layers into a build folder. No
database, no container."""

import base64
import io
import zipfile
from pathlib import Path

import pytest

from app.cloud.call import Refused
from app.cloud.compute import amazon_functions_code as code_files
from app.cloud.compute import amazon_layers
from app.cloud.compute.amazon_functions_invoke import _identity
from app.cloud.compute.settings_compute import ComputeSettings

ACCOUNT = "000000000000"
REGION = "us-east-1"
BASE = "public.ecr.aws/lambda/python:3.13"


def settings() -> ComputeSettings:
    return ComputeSettings.model_validate({"functions_account_id": ACCOUNT})


def zip_of(files: dict[str, bytes]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name, data in files.items():
            archive.writestr(name, data)
    return buffer.getvalue()


def code_of(data: bytes) -> code_files.Code:
    return code_files.Code(data=data, sha256="0" * 64, size=len(data))


def test_plain_name_has_no_version() -> None:
    assert amazon_layers.layer_ref("my-layer", settings(), REGION) == ("my-layer", None)


def test_arn_gives_name_and_version() -> None:
    arn = f"arn:aws:lambda:{REGION}:{ACCOUNT}:layer:my-layer:3"
    assert amazon_layers.layer_ref(arn, settings(), REGION) == ("my-layer", 3)


def test_arn_of_another_region_is_not_found() -> None:
    arn = f"arn:aws:lambda:eu-west-1:{ACCOUNT}:layer:my-layer:3"
    with pytest.raises(Refused):
        amazon_layers.layer_ref(arn, settings(), REGION)


def test_bad_layer_name_is_refused() -> None:
    with pytest.raises(Refused):
        amazon_layers.layer_ref("bad name!", settings(), REGION)


def test_parse_version_needs_region_account_and_number() -> None:
    good = f"arn:aws:lambda:{REGION}:{ACCOUNT}:layer:lib:2"
    assert amazon_layers.parse_version(good, settings(), REGION) == ("lib", 2)
    with pytest.raises(Refused):
        amazon_layers.parse_version(
            f"arn:aws:lambda:{REGION}:{ACCOUNT}:layer:lib", settings(), REGION
        )
    with pytest.raises(Refused):
        amazon_layers.parse_version(
            f"arn:aws:lambda:{REGION}:111111111111:layer:lib:2", settings(), REGION
        )


def test_image_package_cannot_take_layers() -> None:
    with pytest.raises(Refused):
        amazon_layers.check_package(
            {"package": "Image", "layers": [{"arn": "x", "size": 1, "sha256": "a"}]}
        )
    amazon_layers.check_package(
        {"package": "Zip", "layers": [{"arn": "x", "size": 1, "sha256": "a"}]}
    )
    amazon_layers.check_package({"package": "Image", "layers": []})


def test_dockerfile_copies_layers_only_when_there_are_some() -> None:
    assert "/opt" not in code_files.dockerfile_text(BASE)
    assert "COPY .layers/opt/ /opt/" in code_files.dockerfile_text(BASE, layered=True)


def test_build_context_merges_layer_files_under_layers(tmp_path: Path) -> None:
    code = code_of(zip_of({"app.py": b"print(1)"}))
    layer = zip_of({"python/lib.py": b"LIB = 2"})
    context = code_files.build_context(tmp_path, "k1", code, BASE, 10, (layer,))
    assert (context / "app.py").read_bytes() == b"print(1)"
    assert (context / ".layers" / "opt" / "python" / "lib.py").read_bytes() == b"LIB = 2"
    assert "COPY .layers/opt/ /opt/" in (context / "Dockerfile").read_text()


def test_build_context_refuses_a_function_file_in_the_layer_folder(tmp_path: Path) -> None:
    code = code_of(zip_of({".layers/opt/evil.py": b"x"}))
    with pytest.raises(Refused):
        code_files.build_context(tmp_path, "k2", code, BASE, 10, ())


def test_build_context_limits_function_and_layers_together(tmp_path: Path) -> None:
    big = b"a" * 600_000
    code = code_of(zip_of({"app.py": big}))
    layer = zip_of({"python/big.py": big})
    with pytest.raises(Refused):
        code_files.build_context(tmp_path, "k3", code, BASE, 1, (layer,))


def test_identity_keeps_the_code_hash_without_layers() -> None:
    assert _identity("abc", ()) == "abc"
    assert _identity("abc", (("def", b"x"),)) != "abc"
    assert _identity("abc", (("def", b"x"),)) == _identity("abc", (("def", b"x"),))


def test_layer_zip_round_trips_through_base64() -> None:
    data = zip_of({"python/x.py": b"1"})
    decoded = code_files.decode(base64.b64encode(data).decode("ascii"), 1)
    assert decoded.data == data
