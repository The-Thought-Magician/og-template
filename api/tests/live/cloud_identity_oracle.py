# The cloud's client is not in the project, so its imports are not checked.
# pyright: reportMissingImports=false, reportMissingModuleSource=false
"""Oracle IAM checks with Oracle's official Python SDK, against this project's server.

It is not part of the normal test run. From api/:

    uv run --with oci python tests/live/cloud_identity_oracle.py

IDENTITY_CHECK_ENDPOINT is our server's address, such as http://127.0.0.1:8200. Leave it out to
check Oracle's own service, which bills for its users. The rest comes from the environment:
IDENTITY_CHECK_REGION, IDENTITY_CHECK_TENANCY, IDENTITY_CHECK_USER, IDENTITY_CHECK_FINGERPRINT and
IDENTITY_CHECK_KEY_FILE (the admin key config values the server printed, with the private key in a
file). The server must have CLOUD_IDENTITY_ORACLE_ENABLED=true and an admin key with an identity
prefix. Every user, group and policy this run makes has its own name, and the run removes each one
at the end, so nothing is left behind.
"""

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
        "user": env("IDENTITY_CHECK_USER"),
        "tenancy": env("IDENTITY_CHECK_TENANCY"),
        "fingerprint": env("IDENTITY_CHECK_FINGERPRINT"),
        "key_file": env("IDENTITY_CHECK_KEY_FILE"),
        "region": env("IDENTITY_CHECK_REGION"),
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


def main() -> None:
    cfg = config()
    endpoint = os.environ.get("IDENTITY_CHECK_ENDPOINT")
    kwargs: dict[str, Any] = {"service_endpoint": endpoint} if endpoint else {}
    client = oci.identity.IdentityClient(cfg, **kwargs)
    tag = uuid.uuid4().hex[:8]
    # Names start with `app-`, the prefix the admin key of the server is given.
    user_name = f"app-user-{tag}"
    group_name = f"app-group-{tag}"
    policy_name = f"app-policy-{tag}"
    made: dict[str, str] = {}

    def create_user() -> None:
        user = client.create_user(
            oci.identity.models.CreateUserDetails(
                compartment_id=cfg["tenancy"], name=user_name, description="check"
            )
        ).data
        made["user"] = user.id
        assert user.name == user_name

    def get_and_list_users() -> None:
        assert client.get_user(made["user"]).data.name == user_name
        names = [row.name for row in client.list_users(cfg["tenancy"]).data]
        assert user_name in names

    def duplicate_user_is_refused() -> None:
        expect_service_error(
            409,
            lambda: client.create_user(
                oci.identity.models.CreateUserDetails(compartment_id=cfg["tenancy"], name=user_name)
            ),
        )

    def unknown_user_is_hidden() -> None:
        expect_service_error(404, lambda: client.get_user("ocid1.user.oc1..999999999"))

    def group_and_membership() -> None:
        group = client.create_group(
            oci.identity.models.CreateGroupDetails(compartment_id=cfg["tenancy"], name=group_name)
        ).data
        made["group"] = group.id
        client.add_user_to_group(
            oci.identity.models.AddUserToGroupDetails(user_id=made["user"], group_id=group.id)
        )

    def policy_is_kept() -> None:
        policy = client.create_policy(
            oci.identity.models.CreatePolicyDetails(
                compartment_id=cfg["tenancy"],
                name=policy_name,
                description="check",
                statements=[f"Allow group {group_name} to manage buckets in tenancy"],
            )
        ).data
        made["policy"] = policy.id
        assert policy.statements

    def state_and_cleanup() -> None:
        client.update_user_state(
            made["user"], oci.identity.models.UpdateStateDetails(blocked=False)
        )

    def remove_all() -> None:
        if "policy" in made:
            client.delete_policy(made["policy"])
        if "group" in made:
            client.delete_group(made["group"])
        if "user" in made:
            client.delete_user(made["user"])

    check("create user", create_user)
    check("get and list users", get_and_list_users)
    check("duplicate user is a conflict", duplicate_user_is_refused)
    check("unknown user is hidden", unknown_user_is_hidden)
    check("group and membership", group_and_membership)
    check("policy is kept", policy_is_kept)
    check("user state", state_and_cleanup)
    check("remove what this run made", remove_all)
    if FAILURES:
        sys.exit(f"{len(FAILURES)} check(s) failed: {', '.join(FAILURES)}")
    print(f"All checks passed at {dt.datetime.now(dt.UTC).isoformat()}.")


if __name__ == "__main__":
    main()
