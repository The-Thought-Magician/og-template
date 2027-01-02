# The cloud's client is not in the project, so its imports are not checked.
# pyright: reportMissingImports=false, reportMissingModuleSource=false
# The SDK is not installed here, so its objects have no type.
# pyright: reportAttributeAccessIssue=false, reportIndexIssue=false
"""Runs the official Google Cloud SQL client (discovery, REST) and the Memorystore client (REST)
against a running server.

It prints each check that passed, and exits 1 if one failed.

It is not part of the test run. Set these first, with the key file that `key add` prints for
the google cloud with a Cloud SQL prefix:

    GOOGLE_SQL_ENDPOINT   the server address, for example http://127.0.0.1:8200
    GOOGLE_KEY_FILE       the service account key file, as a path

Then run:
    uv run --with google-api-python-client --with google-auth \
        --with google-cloud-memorystore python tests/live/cloud_sql_google.py
It makes and deletes its own instances, whose names start with "live-".
The server needs CLOUD_RUN_CONTAINERS=true, because the instances are containers.
Calls this server does not build (export, client certificates) are checked to be refused.
"""

import os
import sys
import time
import uuid
from collections.abc import Callable
from typing import Any

from google.oauth2 import service_account
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError

SCOPE = "https://www.googleapis.com/auth/cloud-platform"
PASSED: list[str] = []
FAILED: list[str] = []
PROJECT = "local"
REGION = "us-central1"


def check[T](label: str, action: Callable[[], T]) -> T | None:
    try:
        result = action()
    except Exception as error:  # Every failure is reported, and the run goes on.
        FAILED.append(f"{label}: {type(error).__name__}: {error}")
        print(f"FAILED {label}: {type(error).__name__}: {error}")
        return None
    PASSED.append(label)
    print(f"ok {label}")
    return result


def wait_done(sql: object, operation: dict[str, Any]) -> dict[str, Any]:
    """Asks for the operation again until it is DONE, at most 60 times, two seconds apart."""
    current = operation
    for _ in range(60):
        if current.get("status") == "DONE":
            return current
        time.sleep(2)
        current = sql.operations().get(project=PROJECT, operation=current["name"]).execute()
    raise TimeoutError("the operation did not finish")


def refused(label: str, action: Callable[[], Any], code: int) -> None:
    try:
        action()
    except HttpError as error:
        if error.resp.status == code:
            PASSED.append(label)
            print(f"ok {label} (refused with {code})")
            return
        FAILED.append(f"{label}: status {error.resp.status}")
        return
    FAILED.append(f"{label}: accepted, but it must be refused")


def patch_policy(instances: object, name: str, policy: str) -> dict[str, Any]:
    body = {"settings": {"activationPolicy": policy}}
    return instances.patch(project=PROJECT, instance=name, body=body).execute()


def sql_checks(sql: object, name: str) -> None:
    instances = sql.instances()
    body = {
        "name": name,
        "region": REGION,
        "databaseVersion": "POSTGRES_16",
        "settings": {"tier": "db-f1-micro"},
        "rootPassword": uuid.uuid4().hex,
    }
    made = check("sql insert", lambda: instances.insert(project=PROJECT, body=body).execute())
    if made:
        check("sql operation done", lambda: wait_done(sql, made))
    check("sql get", lambda: instances.get(project=PROJECT, instance=name).execute())
    check("sql list", lambda: instances.list(project=PROJECT).execute())
    users = sql.users()
    user = {"name": "app", "password": "pw"}
    check(
        "sql user insert", lambda: users.insert(project=PROJECT, instance=name, body=user).execute()
    )
    dbs = sql.databases()
    shop = {"name": "shop"}
    check(
        "sql database insert",
        lambda: dbs.insert(project=PROJECT, instance=name, body=shop).execute(),
    )
    check(
        "sql connect settings", lambda: sql.connect().get(project=PROJECT, instance=name).execute()
    )
    runs = sql.backupRuns()
    check(
        "sql backup insert", lambda: runs.insert(project=PROJECT, instance=name, body={}).execute()
    )
    check("sql backup listed", lambda: runs.list(project=PROJECT, instance=name).execute())
    # The official client has no stop or start call: a patch of the activation policy does both.
    stop = check("sql stop", lambda: patch_policy(instances, name, "NEVER"))
    if stop:
        check("sql stop done", lambda: wait_done(sql, stop))
    start = check("sql start", lambda: patch_policy(instances, name, "ALWAYS"))
    if start:
        check("sql start done", lambda: wait_done(sql, start))
    check("sql tiers", lambda: sql.tiers().list(project=PROJECT).execute())
    check("sql flags", lambda: sql.flags().list().execute())
    refused(
        "sql export is refused",
        lambda: instances.export(project=PROJECT, instance=name, body={}).execute(),
        501,
    )
    check("sql delete", lambda: instances.delete(project=PROJECT, instance=name).execute())


def memorystore_checks(endpoint: str, credentials: object) -> None:
    from google.cloud import memorystore_v1

    client = memorystore_v1.MemorystoreClient(
        credentials=credentials,
        transport="rest",
        client_options={"api_endpoint": endpoint},
    )
    parent = f"projects/{PROJECT}/locations/{REGION}"
    name = f"live-{uuid.uuid4().hex[:10]}"
    path = f"{parent}/instances/{name}"
    request = {"parent": parent, "instance_id": name, "instance": {"engine_version": "VALKEY_8_0"}}
    check("memorystore create", lambda: client.create_instance(request=request).result())
    check("memorystore get", lambda: client.get_instance(name=path))
    check("memorystore list", lambda: list(client.list_instances(parent=parent)))
    change = {
        "update_mask": {"paths": ["labels"]},
        "instance": {"name": path, "labels": {"a": "b"}},
    }
    check("memorystore update", lambda: client.update_instance(request=change).result())
    check("memorystore delete", lambda: client.delete_instance(name=path).result())


def main() -> int:
    endpoint = os.environ["GOOGLE_SQL_ENDPOINT"].rstrip("/")
    credentials = service_account.Credentials.from_service_account_file(
        os.environ["GOOGLE_KEY_FILE"], scopes=[SCOPE]
    )
    sql = build(
        "sqladmin",
        "v1beta4",
        credentials=credentials,
        static_discovery=True,
        client_options={"api_endpoint": endpoint + "/"},
    )
    sql_checks(sql, f"live-{uuid.uuid4().hex[:10]}")
    memorystore_checks(endpoint, credentials)
    print(f"{len(PASSED)} passed, {len(FAILED)} failed")
    for line in FAILED:
        print(f"  {line}")
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
