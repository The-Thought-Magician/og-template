# The cloud's clients are not in the project, so their imports are not checked.
# pyright: reportMissingImports=false, reportMissingModuleSource=false
# The SDKs are not installed here, so their objects have no type.
# pyright: reportAttributeAccessIssue=false, reportIndexIssue=false
"""Runs the official Google clients of Cloud Run v2, Cloud Functions v2, Cloud Build v1 and
Artifact Registry v1 over gRPC against a running server. It prints each check that passed, and
exits 1 if one failed. Reads and refusals only: it creates nothing and starts no container.

Set these first, with the key file `key add --cloud google` printed:

    GOOGLE_COMPUTE_GRPC_ADDRESS   the gRPC address, for example 127.0.0.1:8203 (no http:// prefix)
    GOOGLE_KEY_FILE               the service account key file, as a path

Then run:
    uv run --with google-cloud-run --with google-cloud-functions --with google-cloud-build
    --with google-cloud-artifact-registry --with google-auth
    python tests/live/cloud_compute_google_grpc.py

A call with no token must be refused with UNAUTHENTICATED, as Google answers it.
"""

import collections
import os
import sys
from collections.abc import Callable

import grpc
from google.auth.credentials import Credentials
from google.auth.transport.requests import Request
from google.cloud import artifactregistry_v1, functions_v2, run_v2
from google.cloud.artifactregistry_v1.services.artifact_registry.transports import (
    ArtifactRegistryGrpcTransport,
)
from google.cloud.devtools import cloudbuild_v1
from google.cloud.devtools.cloudbuild_v1.services.cloud_build.transports import (
    CloudBuildGrpcTransport,
)
from google.cloud.functions_v2.services.function_service.transports import (
    FunctionServiceGrpcTransport,
)
from google.cloud.run_v2.services.services.transports import ServicesGrpcTransport
from google.oauth2 import service_account

PASSED: list[str] = []
FAILED: list[str] = []
PROJECT = "live-project"
# The server's own region (CLOUD_REGION): the REST door answers only this location.
REGION = os.environ.get("GOOGLE_COMPUTE_REGION", "us-east-1")
LOCATION = f"projects/{PROJECT}/locations/{REGION}"


def check(label: str, action: Callable[[], object]) -> None:
    try:
        action()
    except Exception as error:  # Every failure is reported, and the run goes on.
        FAILED.append(label)
        print(f"FAILED {label}: {type(error).__name__}: {error}")
        return
    PASSED.append(label)
    print(f"passed {label}")


class _Details(
    collections.namedtuple(
        "_Details",
        ("method", "timeout", "metadata", "credentials", "wait_for_ready", "compression"),
    ),
    grpc.ClientCallDetails,
):
    pass


class BearerInterceptor(grpc.UnaryUnaryClientInterceptor):
    """Adds the service account's bearer token to each unary call, as the REST calls carry it."""

    def __init__(self, token: str) -> None:
        self.token = token

    def intercept_unary_unary(  # pyright: ignore[reportIncompatibleMethodOverride]  # grpc names them alike
        self,
        continuation: Callable[[grpc.ClientCallDetails, object], object],
        client_call_details: grpc.ClientCallDetails,
        request: object,
    ) -> object:
        details = client_call_details
        metadata = list(details.metadata or []) + [("authorization", f"Bearer {self.token}")]
        moved = _Details(
            details.method,
            details.timeout,
            metadata,
            details.credentials,
            details.wait_for_ready,
            details.compression,
        )
        return continuation(moved, request)


def main() -> int:
    address = os.environ["GOOGLE_COMPUTE_GRPC_ADDRESS"]
    credentials: Credentials = service_account.Credentials.from_service_account_file(
        os.environ["GOOGLE_KEY_FILE"], scopes=["https://www.googleapis.com/auth/cloud-platform"]
    )
    credentials.refresh(Request())
    plain = grpc.insecure_channel(address)  # the gRPC port is on 127.0.0.1, without TLS
    signed = grpc.intercept_channel(plain, BearerInterceptor(str(credentials.token)))

    run = run_v2.ServicesClient(transport=ServicesGrpcTransport(channel=signed))
    functions = functions_v2.FunctionServiceClient(
        transport=FunctionServiceGrpcTransport(channel=signed)
    )
    builds = cloudbuild_v1.CloudBuildClient(transport=CloudBuildGrpcTransport(channel=signed))
    registry = artifactregistry_v1.ArtifactRegistryClient(
        transport=ArtifactRegistryGrpcTransport(channel=signed)
    )
    check("Cloud Run lists services", lambda: list(run.list_services(parent=LOCATION)))
    check(
        "Cloud Functions lists functions", lambda: list(functions.list_functions(parent=LOCATION))
    )
    check(
        "Cloud Build lists builds",
        lambda: list(builds.list_builds(project_id=PROJECT)),
    )
    check(
        "Artifact Registry lists repositories",
        lambda: list(registry.list_repositories(parent=LOCATION)),
    )

    bare = services_without_token(address)
    check(
        "Cloud Run refuses a call with no token",
        lambda: expect_refused(lambda: bare.list_services(parent=LOCATION)),
    )
    print(f"{len(PASSED)} passed, {len(FAILED)} failed")
    return 1 if FAILED else 0


def services_without_token(address: str) -> run_v2.ServicesClient:
    return run_v2.ServicesClient(
        transport=ServicesGrpcTransport(channel=grpc.insecure_channel(address))
    )


def expect_refused(call: Callable[[], object]) -> None:
    try:
        call()
    except Exception as error:  # the client raises a gRPC error as its own class
        status = (
            error.code()
            if isinstance(error, grpc.RpcError)
            else getattr(error, "grpc_status_code", None)
        )
        if status != grpc.StatusCode.UNAUTHENTICATED:
            raise AssertionError(f"answered {status}") from None
        return
    raise AssertionError("accepted a call with no token")


if __name__ == "__main__":
    sys.exit(main())
