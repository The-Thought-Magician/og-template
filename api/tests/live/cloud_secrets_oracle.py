# The cloud's client is not in the project, so its imports are not checked.
# pyright: reportMissingImports=false, reportMissingModuleSource=false
"""Oracle Vault secrets checks with Oracle's official Python SDK, against this project's server.

It is not part of the normal test run. From api/:

    uv run --with oci python tests/live/cloud_secrets_oracle.py

ORACLE_CHECK_ENDPOINT is our server's address, such as http://127.0.0.1:8200. Leave it out to check
Oracle's own service, which bills for its secrets. The rest comes from the environment:
ORACLE_CHECK_REGION, ORACLE_CHECK_TENANCY, ORACLE_CHECK_USER, ORACLE_CHECK_FINGERPRINT (the key
config values the server printed), ORACLE_CHECK_KEY_FILE (the private key in a file), and
ORACLE_CHECK_COMPARTMENT, ORACLE_CHECK_VAULT and ORACLE_CHECK_KEY, which are ids the server keeps
as given. Every secret it makes has this run's own name and is scheduled for deletion at the end.
Our server removes a secret only after its deletion time, so the checks leave it pending for a day.
"""

import base64
import datetime as dt
import os
import sys
import traceback
import uuid
from collections.abc import Callable
from typing import Any

import oci
from oci.exceptions import ServiceError

FAILURES: list[str] = []


def env(name: str) -> str:
    value = os.environ.get(name)
    if not value:
        sys.exit(f"Set {name}.")
    return value


def config() -> dict[str, str]:
    return {
        "user": env("ORACLE_CHECK_USER"),
        "tenancy": env("ORACLE_CHECK_TENANCY"),
        "fingerprint": env("ORACLE_CHECK_FINGERPRINT"),
        "key_file": env("ORACLE_CHECK_KEY_FILE"),
        "region": env("ORACLE_CHECK_REGION"),
    }


def check(name: str, work: Callable[[], None]) -> None:
    try:
        work()
    except Exception:
        FAILURES.append(name)
        print(f"FAIL {name}")
        traceback.print_exc()
    else:
        print(f"PASS {name}")


def expect_service_error(status: int, work: Callable[[], Any]) -> None:
    try:
        work()
    except ServiceError as error:
        assert error.status == status, (error.status, error.code, error.message)
        return
    raise AssertionError(f"expected HTTP {status}")


def text_of(bundle: oci.response.Response) -> str:
    return base64.b64decode(bundle.data.secret_bundle_content.content).decode()


def b64(text: str) -> str:
    return base64.b64encode(text.encode()).decode()


def main() -> None:
    endpoint = os.environ.get("ORACLE_CHECK_ENDPOINT")
    settings = config()
    compartment = env("ORACLE_CHECK_COMPARTMENT")
    vault = env("ORACLE_CHECK_VAULT")
    key = env("ORACLE_CHECK_KEY")
    vaults = oci.vault.VaultsClient(settings, service_endpoint=endpoint)
    secrets = oci.secrets.SecretsClient(settings, service_endpoint=endpoint)
    name = f"live-{uuid.uuid4().hex[:12]}"
    state: dict[str, Any] = {}
    later = dt.datetime.now(dt.UTC) + dt.timedelta(days=2)

    def create() -> None:
        details = oci.vault.models.CreateSecretDetails(
            compartment_id=compartment,
            key_id=key,
            secret_name=name,
            vault_id=vault,
            description="Made by the live check",
            secret_content=oci.vault.models.Base64SecretContentDetails(
                content_type="BASE64", content=b64("one")
            ),
        )
        made = vaults.create_secret(details)
        state["id"] = made.data.id
        assert made.data.lifecycle_state == "ACTIVE", made.data.lifecycle_state
        assert made.data.current_version_number == 1

    def read() -> None:
        got = vaults.get_secret(state["id"])
        assert got.data.secret_name == name
        assert got.headers.get("etag"), "no etag"
        state["etag"] = got.headers["etag"]
        listed = vaults.list_secrets(compartment, name=name, vault_id=vault)
        assert [row.id for row in listed.data] == [state["id"]]

    def update() -> None:
        changed = vaults.update_secret(
            state["id"],
            oci.vault.models.UpdateSecretDetails(
                description="Changed",
                secret_content=oci.vault.models.Base64SecretContentDetails(
                    content_type="BASE64", content=b64("two")
                ),
            ),
            if_match=state["etag"],
        )
        assert changed.data.current_version_number == 2

    def stale_update_is_refused() -> None:
        expect_service_error(
            412,
            lambda: vaults.update_secret(
                state["id"],
                oci.vault.models.UpdateSecretDetails(description="Late"),
                if_match=state["etag"],
            ),
        )

    def versions() -> None:
        one = vaults.get_secret_version(state["id"], 1)
        assert one.data.version_number == 1
        listed = vaults.list_secret_versions(state["id"])
        assert [row.version_number for row in listed.data] == [2, 1]

    def bundles() -> None:
        current = secrets.get_secret_bundle(state["id"])
        assert text_of(current) == "two"
        first = secrets.get_secret_bundle(state["id"], version_number=1)
        assert text_of(first) == "one"
        by_name = secrets.get_secret_bundle_by_name(name, vault)
        assert text_of(by_name) == "two"
        listed = secrets.list_secret_bundle_versions(state["id"])
        assert [row.version_number for row in listed.data] == [2, 1]

    def version_deletion() -> None:
        vaults.schedule_secret_version_deletion(
            state["id"],
            1,
            oci.vault.models.ScheduleSecretVersionDeletionDetails(time_of_deletion=later),
        )
        vaults.cancel_secret_version_deletion(state["id"], 1)

    def secret_deletion() -> None:
        vaults.schedule_secret_deletion(
            state["id"],
            oci.vault.models.ScheduleSecretDeletionDetails(time_of_deletion=later),
        )
        pending = vaults.get_secret(state["id"])
        assert pending.data.lifecycle_state == "PENDING_DELETION"
        vaults.cancel_secret_deletion(state["id"])

    def compartment_change() -> None:
        vaults.change_secret_compartment(
            state["id"],
            oci.vault.models.ChangeSecretCompartmentDetails(compartment_id=compartment),
        )

    def rotation_is_refused() -> None:
        expect_service_error(501, lambda: vaults.rotate_secret(state["id"]))
        expect_service_error(501, lambda: vaults.cancel_secret_rotation(state["id"]))

    def missing_is_404() -> None:
        expect_service_error(404, lambda: vaults.get_secret("ocid1.vaultsecret.oc1..ffff"))

    def clean_up() -> None:
        vaults.schedule_secret_deletion(
            state["id"],
            oci.vault.models.ScheduleSecretDeletionDetails(time_of_deletion=later),
        )

    steps = [
        ("create", create),
        ("get and list", read),
        ("update with if-match", update),
        ("stale if-match is refused", stale_update_is_refused),
        ("versions", versions),
        ("bundles by id, number and name", bundles),
        ("version deletion and cancel", version_deletion),
        ("secret deletion and cancel", secret_deletion),
        ("change compartment", compartment_change),
        ("rotation is refused", rotation_is_refused),
        ("missing secret is 404", missing_is_404),
        ("clean up", clean_up),
    ]
    for step_name, work in steps:
        if step_name != "create" and "id" not in state:
            FAILURES.append(step_name)
            print(f"SKIP {step_name}: no secret was made")
            continue
        check(step_name, work)
    if FAILURES:
        sys.exit(f"{len(FAILURES)} check(s) failed: {', '.join(FAILURES)}")
    print(f"All {len(steps)} checks passed.")


if __name__ == "__main__":
    main()
