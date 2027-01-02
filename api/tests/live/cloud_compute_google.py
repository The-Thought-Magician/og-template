# The cloud's client is not in the project, so its imports are not checked.
# pyright: reportMissingImports=false, reportMissingModuleSource=false
# The SDK is not installed here, so its objects have no type.
# pyright: reportAttributeAccessIssue=false, reportIndexIssue=false
"""Runs the official Google Cloud Functions and Cloud Build clients (REST transport) against a
running server.

Needs the two clients, which are not in the project: `google-cloud-functions` and
`google-cloud-build`.
Set OUR_CLOUD_URL to the server's address and OUR_CLOUD_TOKEN to a bearer token from its
/google/token.
The server needs GOOGLE_FUNCTIONS_ENABLED=true, CLOUD_RUN_CONTAINERS=true and a runtime in
GOOGLE_FUNCTIONS_RUNTIMES, see docs/cloud/compute-google.md. Run once, at the end, by the main
session.
"""

import io
import os
import tarfile
import zipfile

import httpx
from google.cloud import functions_v2
from google.cloud.devtools import cloudbuild_v1 as build_v1
from google.cloud.functions_v2.types import functions
from google.oauth2.credentials import Credentials

URL = os.environ.get("OUR_CLOUD_URL", "http://127.0.0.1:8200")
TOKEN = os.environ.get("OUR_CLOUD_TOKEN", "")
PROJECT = "test-project"
REGION = os.environ.get("OUR_CLOUD_REGION", "us-east-1")
FUNCTION = "live-hello"
RUNTIME = os.environ.get("OUR_CLOUD_RUNTIME", "python312")


def archive() -> bytes:
    """A small source archive made here, so nothing from a real project is sent."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as zf:
        zf.writestr("main.py", "def hello(request):\n    return 'hi'\n")
    return buffer.getvalue()


def tar_archive() -> bytes:
    """The build's source: a plain tar of the files and folders, as Cloud Build takes it."""
    data = io.BytesIO()
    with tarfile.open(fileobj=data, mode="w") as tf:
        body = b"def hello(request):\n    return 'hi'\n"
        info = tarfile.TarInfo("main.py")
        info.size = len(body)
        tf.addfile(info, io.BytesIO(body))
    return data.getvalue()


def functions_client() -> functions_v2.FunctionServiceClient:
    return functions_v2.FunctionServiceClient(
        credentials=Credentials(TOKEN),
        transport="rest",
        client_options={"api_endpoint": URL},
    )


def builds_client() -> build_v1.CloudBuildClient:
    return build_v1.CloudBuildClient(
        credentials=Credentials(TOKEN),
        transport="rest",
        client_options={"api_endpoint": URL},
    )


def main() -> None:
    parent = f"projects/{PROJECT}/locations/{REGION}"
    client = functions_client()
    made = client.generate_upload_url(request={"parent": parent})
    sent = httpx.put(
        made.upload_url, content=archive(), headers={"Content-Type": "application/zip"}, timeout=30
    )
    sent.raise_for_status()
    fn = functions.Function(
        build_config=functions.BuildConfig(
            runtime=RUNTIME,
            entry_point="hello",
            source=functions.Source(storage_source=made.storage_source),
        ),
    )
    operation = client.create_function(parent=parent, function=fn, function_id=FUNCTION)
    print("create operation", operation.operation.name)
    print("get", client.get_function(name=f"{parent}/functions/{FUNCTION}").state)
    print("list", [item.name for item in client.list_functions(parent=parent)])
    deleted = client.delete_function(name=f"{parent}/functions/{FUNCTION}")
    print("delete done", deleted.done())
    builds = builds_client()
    # The build's operation ends when the build does: its result is the build, and it must have
    # succeeded.
    # A build takes an uploaded archive as its source, so a new upload is made for it.
    again = client.generate_upload_url(request={"parent": parent})
    httpx.put(
        again.upload_url,
        content=tar_archive(),
        headers={"Content-Type": "application/x-tar"},
        timeout=30,
    ).raise_for_status()
    operation = builds.create_build(
        project_id=PROJECT,
        build={
            "source": {
                "storage_source": {
                    "bucket": again.storage_source.bucket,
                    "object_": again.storage_source.object_,
                }
            },
            "steps": [{"name": "alpine:3.20", "args": ["echo", "hi"]}],
        },
    )
    print("build operation", operation.operation.name)
    done = operation.result(timeout=900)
    print("build status", done.status.name)
    assert done.status.name == "SUCCESS", done.status.name
    print("builds", [item.id for item in builds.list_builds(project_id=PROJECT)])


if __name__ == "__main__":
    main()
