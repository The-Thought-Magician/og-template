# The cloud's client is not in the project, so its imports are not checked.
# pyright: reportMissingImports=false, reportMissingModuleSource=false
"""Runs the official Google API client (google-api-python-client, Cloud DNS v1) against a running
server. It prints each check that passed, and exits 1 if one failed.

It is not part of the test run. Set these first, with the key file `key add --cloud google` printed:

    GOOGLE_NETWORK_ENDPOINT   the server address, for example http://127.0.0.1:8200
    GOOGLE_KEY_FILE           the service account key file, as a path

Then run:
    uv run --with google-api-python-client --with google-auth python
    tests/live/cloud_network_google.py
It makes and deletes its own zone, whose name starts with "live-". Its records are under that zone.
The server's DNS part must be on (GOOGLE_NETWORK_DNS_ENABLED=true); the gateway and balancer calls
are not run here. The call for a record type this machine does not serve is checked to be refused.
"""

import os
import sys
import uuid
from collections.abc import Callable
from typing import Any

from google.oauth2 import service_account
from googleapiclient import discovery
from googleapiclient.errors import HttpError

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


def refused(label: str, status: int, action: Callable[[], Any]) -> None:
    """The call must be refused with this HTTP status, as the cloud would."""

    def expect() -> None:
        try:
            action()
        except HttpError as error:
            if error.resp.status != status:
                raise AssertionError(f"answered {error.resp.status}, expected {status}") from None
            return
        raise AssertionError(f"accepted, expected a refusal with {status}")

    check(label, expect)


def main() -> None:
    endpoint = os.environ["GOOGLE_NETWORK_ENDPOINT"].rstrip("/")
    credentials = service_account.Credentials.from_service_account_file(
        os.environ["GOOGLE_KEY_FILE"],
        scopes=["https://www.googleapis.com/auth/cloud-platform"],
    )
    project = credentials.project_id or "local"
    dns = discovery.build(
        "dns", "v1", credentials=credentials, static_discovery=True,
        client_options={"api_endpoint": endpoint},
    )  # fmt: skip
    zone_name = f"live-{uuid.uuid4().hex[:8]}"
    dns_name = f"{zone_name}.example."
    zones = dns.managedZones()
    check(
        "create a zone",
        lambda: zones.create(
            project=project, body={"name": zone_name, "dnsName": dns_name}
        ).execute(),
    )  # noqa: E501
    check("list zones", lambda: zones.list(project=project).execute())
    change = dns.changes()
    addition = {"name": f"www.{dns_name}", "type": "A", "ttl": 300, "rrdatas": ["10.0.0.1"]}
    check(
        "add a record",
        lambda: change.create(
            project=project, managedZone=zone_name, body={"additions": [addition]}
        ).execute(),
    )  # noqa: E501
    rrsets = dns.resourceRecordSets()
    check(
        "get the record",
        lambda: rrsets.get(
            project=project, managedZone=zone_name, name=f"www.{dns_name}", type="A"
        ).execute(),
    )  # noqa: E501
    check(
        "list the record sets",
        lambda: rrsets.list(project=project, managedZone=zone_name).execute(),
    )
    refused(
        "an HTTPS record type is refused",
        501,
        lambda: change.create(
            project=project,
            managedZone=zone_name,
            body={
                "additions": [
                    {
                        "name": f"h.{dns_name}",
                        "type": "HTTPS",
                        "ttl": 300,
                        "rrdatas": ["1 . alpn=h2"],
                    }
                ]
            },
        ).execute(),
    )  # noqa: E501
    check(
        "delete the record",
        lambda: change.create(
            project=project, managedZone=zone_name, body={"deletions": [addition]}
        ).execute(),
    )  # noqa: E501
    check("delete the zone", lambda: zones.delete(project=project, managedZone=zone_name).execute())
    print(f"{len(PASSED)} passed, {len(FAILED)} failed")
    for line in FAILED:
        print(line)
    sys.exit(1 if FAILED else 0)


if __name__ == "__main__":
    main()
