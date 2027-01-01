# The cloud's client is not in the project, so its imports are not checked.
# pyright: reportMissingImports=false, reportMissingModuleSource=false
"""Runs the official Google Secret Manager client (REST) against a running server.

It prints each check that passed, and exits 1 if one failed.

It is not part of the test run. Set these first, with the key file `key add --cloud google` printed:

    GOOGLE_SECRETS_ENDPOINT   the server address, for example http://127.0.0.1:8200
    GOOGLE_KEY_FILE           the service account key file, as a path
    GOOGLE_SECRETS_LOCATION   optional: the server's region, default us-east-1

Then run:
    uv run --with google-cloud-secret-manager python tests/live/cloud_secrets_google.py
It makes and deletes its own secrets and backups, whose names start with "live-".
Calls this server does not build (IAM, rotation) are checked to be refused as not implemented.
"""

import os
import sys
import uuid
from collections.abc import Callable
from typing import Any

from google.api_core import exceptions as errors
from google.cloud.secretmanager_v1 import SecretManagerServiceClient, SecretOperationsServiceClient
from google.oauth2 import service_account
from google.protobuf import field_mask_pb2

PASSED: list[str] = []
FAILED: list[str] = []


def check[T](label: str, action: Callable[[], T]) -> T | None:
    try:
        result = action()
    except Exception as error:  # Every failure is reported, and the run goes on.
        FAILED.append(f"{label}: {type(error).__name__}: {error}")
        print(f"FAILED {label}: {type(error).__name__}: {error}")
        return None
    PASSED.append(label)
    print(f"passed {label}")
    return result


def refused(label: str, code: int, action: Callable[[], Any]) -> None:
    """The call must be refused with this HTTP status, as the cloud would."""

    def expect() -> None:
        try:
            action()
        except errors.GoogleAPICallError as error:
            if error.code != code:
                raise AssertionError(f"answered {error.code}, expected {code}") from None
            return
        raise AssertionError(f"accepted, expected a refusal with {code}")

    check(label, expect)


def expect_equal(left: object, right: object) -> None:
    if left != right:
        raise AssertionError(f"{left!r} is not {right!r}")


def main() -> None:
    endpoint = os.environ["GOOGLE_SECRETS_ENDPOINT"].rstrip("/")
    location = os.environ.get("GOOGLE_SECRETS_LOCATION", "us-east-1")
    credentials = service_account.Credentials.from_service_account_file(
        os.environ["GOOGLE_KEY_FILE"],
        scopes=["https://www.googleapis.com/auth/cloud-platform"],
    )
    project = credentials.project_id or "local"
    options = {"api_endpoint": endpoint}
    secrets = SecretManagerServiceClient(
        client_options=options, transport="rest", credentials=credentials
    )
    ops = SecretOperationsServiceClient(
        client_options=options, transport="rest", credentials=credentials
    )
    run = f"live-{uuid.uuid4().hex[:10]}"
    parent = f"projects/{project}"
    here = f"{parent}/locations/{location}"
    name = f"{parent}/secrets/{run}"
    regional = f"{here}/secrets/{run}-r"
    backup = f"{here}/backups/{run}-b"
    restored = f"{run}-restored"
    try:
        exercise_global(secrets, parent, name, run)
        exercise_regional(secrets, here, regional, run)
        exercise_backups(secrets, ops, here, name, backup, restored, run)
        exercise_locations(secrets, ops, parent, location)
    finally:
        for leftover in (
            name,
            regional,
            f"{parent}/secrets/{restored}",
            f"{here}/secrets/{restored}",
        ):
            cleanup(secrets, leftover)
    print(f"\n{len(PASSED)} passed, {len(FAILED)} failed")
    if FAILED:
        sys.exit(1)


def cleanup(secrets: SecretManagerServiceClient, name: str) -> None:
    try:
        secrets.delete_secret(request={"name": name})
    except errors.GoogleAPICallError:
        pass


def exercise_global(secrets: SecretManagerServiceClient, parent: str, name: str, run: str) -> None:
    secret_id = name.rsplit("/", 1)[1]
    check(
        "create_secret",
        lambda: secrets.create_secret(
            request={
                "parent": parent,
                "secret_id": secret_id,
                "secret": {"replication": {"automatic": {}}, "labels": {"run": run}},
            }
        ),
    )
    check("get_secret", lambda: secrets.get_secret(request={"name": name}))
    listed = check(
        "list_secrets",
        lambda: [item.name for item in secrets.list_secrets(request={"parent": parent})],
    )
    if listed is not None:
        expect_equal(name in listed, True)
    check(
        "update_secret",
        lambda: secrets.update_secret(
            request={
                "secret": {"name": name, "labels": {"run": run, "step": "updated"}},
                "update_mask": field_mask_pb2.FieldMask(paths=["labels"]),
            }
        ),
    )
    first = check(
        "add_secret_version",
        lambda: secrets.add_secret_version(request={"parent": name, "payload": {"data": b"first"}}),
    )
    check(
        "get_secret_version",
        lambda: secrets.get_secret_version(request={"name": f"{name}/versions/1"}),
    )
    versions = check(
        "list_secret_versions",
        lambda: [item.name for item in secrets.list_secret_versions(request={"parent": name})],
    )
    if versions is not None:
        expect_equal(len(versions), 1)
    if first is not None:
        check(
            "access_secret_version",
            lambda: expect_equal(
                secrets.access_secret_version(
                    request={"name": f"{name}/versions/latest"}
                ).payload.data,
                b"first",
            ),
        )
    check(
        "disable_secret_version",
        lambda: secrets.disable_secret_version(request={"name": f"{name}/versions/1"}),
    )
    refused(
        "access_secret_version refuses a disabled version",
        400,
        lambda: secrets.access_secret_version(request={"name": f"{name}/versions/1"}),
    )
    check(
        "enable_secret_version",
        lambda: secrets.enable_secret_version(request={"name": f"{name}/versions/1"}),
    )
    check(
        "destroy_secret_version",
        lambda: secrets.destroy_secret_version(request={"name": f"{name}/versions/1"}),
    )
    refused(
        "get_iam_policy is not built",
        501,
        lambda: secrets.get_iam_policy(request={"resource": name}),
    )
    refused(
        "set_iam_policy is not built",
        501,
        lambda: secrets.set_iam_policy(request={"resource": name, "policy": {"version": 1}}),
    )
    refused(
        "test_iam_permissions is not built",
        501,
        lambda: secrets.test_iam_permissions(
            request={"resource": name, "permissions": ["secretmanager.versions.access"]}
        ),
    )
    refused(
        "enable_managed_rotation is not built",
        501,
        lambda: secrets.enable_managed_rotation(
            request={
                "parent": name,
                "cloud_sql_single_user_credentials": {"username": "u", "instance_id": "i"},
            }
        ),
    )
    refused(
        "rotate_secret is not built",
        501,
        lambda: secrets.rotate_secret(request={"parent": name}),
    )
    check("delete_secret", lambda: secrets.delete_secret(request={"name": name}))
    refused("get_secret after delete", 404, lambda: secrets.get_secret(request={"name": name}))


def exercise_regional(
    secrets: SecretManagerServiceClient, here: str, regional: str, run: str
) -> None:
    secret_id = regional.rsplit("/", 1)[1]
    check(
        "regional create_secret",
        lambda: secrets.create_secret(
            request={"parent": here, "secret_id": secret_id, "secret": {"labels": {"run": run}}}
        ),
    )
    check(
        "regional add_secret_version",
        lambda: secrets.add_secret_version(
            request={"parent": regional, "payload": {"data": b"regional"}}
        ),
    )
    check(
        "regional access_secret_version",
        lambda: expect_equal(
            secrets.access_secret_version(
                request={"name": f"{regional}/versions/latest"}
            ).payload.data,
            b"regional",
        ),
    )
    check(
        "regional list_secrets",
        lambda: expect_equal(
            [item.name for item in secrets.list_secrets(request={"parent": here})], [regional]
        ),
    )
    check("regional delete_secret", lambda: secrets.delete_secret(request={"name": regional}))


def exercise_backups(
    secrets: SecretManagerServiceClient,
    ops: SecretOperationsServiceClient,
    here: str,
    name: str,
    backup: str,
    restored: str,
    run: str,
) -> None:
    project = here.split("/")[1]
    check(
        "create the secret to back up",
        lambda: secrets.create_secret(
            request={
                "parent": f"projects/{project}",
                "secret_id": name.rsplit("/", 1)[1],
                "secret": {"replication": {"automatic": {}}},
            }
        ),
    )
    check(
        "give it a value",
        lambda: secrets.add_secret_version(request={"parent": name, "payload": {"data": b"kept"}}),
    )
    made = check(
        "create_backup",
        lambda: ops.create_backup(
            request={
                "parent": here,
                "backup_id": backup.rsplit("/", 1)[1],
                "backup": {"source_secret": name, "labels": {"run": run}},
            }
        ),
    )
    if made is None:
        return
    op_name = made.operation.name
    check("create_backup result", lambda: made.result(timeout=60))
    check("get_backup", lambda: ops.get_backup(request={"name": backup}))
    check(
        "list_backups",
        lambda: expect_equal(
            [item.name for item in ops.list_backups(request={"parent": here})].count(backup), 1
        ),
    )
    check(
        "update_backup",
        lambda: ops.update_backup(
            request={
                "backup": {"name": backup, "labels": {"run": run, "step": "updated"}},
                "update_mask": field_mask_pb2.FieldMask(paths=["labels"]),
            }
        ).result(timeout=60),
    )
    check(
        "restore_backup",
        lambda: ops.restore_backup(
            request={
                "name": backup,
                "destination_secret_id": restored,
                "destination_secret_parent": f"projects/{project}",
            }
        ).result(timeout=60),
    )
    check(
        "list_operations",
        lambda: expect_equal(len(ops.list_operations(request={"name": here}).operations) > 0, True),
    )
    check("get_operation", lambda: ops.get_operation(request={"name": op_name}))
    refused(
        "cancel_operation refuses a done operation",
        400,
        lambda: ops.cancel_operation(request={"name": op_name}),
    )
    check("delete_backup", lambda: ops.delete_backup(request={"name": backup}).result(timeout=60))
    check("delete the backed up secret", lambda: secrets.delete_secret(request={"name": name}))
    refused("get_backup after delete", 404, lambda: ops.get_backup(request={"name": backup}))
    cleanup(secrets, f"projects/{project}/secrets/{restored}")


def exercise_locations(
    secrets: SecretManagerServiceClient,
    ops: SecretOperationsServiceClient,
    parent: str,
    location: str,
) -> None:
    check(
        "list_locations",
        lambda: expect_equal(
            [
                item.location_id
                for item in secrets.list_locations(request={"name": parent}).locations
            ],
            [location],
        ),
    )
    check(
        "get_location",
        lambda: expect_equal(
            secrets.get_location(request={"name": f"{parent}/locations/{location}"}).location_id,
            location,
        ),
    )
    check(
        "ops list_locations",
        lambda: ops.list_locations(request={"name": parent}),
    )


if __name__ == "__main__":
    main()
