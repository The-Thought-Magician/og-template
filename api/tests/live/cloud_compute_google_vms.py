# The cloud's client is not in the project, so its imports are not checked.
# pyright: reportMissingImports=false, reportMissingModuleSource=false
# The SDK is not installed here, so its objects have no type.
# pyright: reportAttributeAccessIssue=false, reportIndexIssue=false
"""Runs the official Google Cloud Compute Engine client (google-cloud-compute, REST transport)
against a running server.

It prints each check that passed. It is not part of the test run, and it runs once, at the end of
the list.
The server must have GOOGLE_VMS_ENABLED=true, CLOUD_RUN_CONTAINERS=true, a zone in GOOGLE_VMS_ZONES
and an image in
GOOGLE_VMS_IMAGES. Set these first:

    GCE_URL        the server address, for example http://127.0.0.1:8200
    GCE_KEY_FILE   the service account file that `key add --cloud google --vms app-` printed
    GCE_PROJECT    the project id the server answers for
    GCE_ZONE       a zone in GOOGLE_VMS_ZONES
    GCE_PREFIX     the name prefix of that key, for example app-
"""

import os
import sys

from google.cloud import compute_v1
from google.oauth2 import service_account


def main() -> int:
    url, key_file = os.environ["GCE_URL"], os.environ["GCE_KEY_FILE"]
    project, zone, prefix = (
        os.environ["GCE_PROJECT"],
        os.environ["GCE_ZONE"],
        os.environ["GCE_PREFIX"],
    )
    creds = service_account.Credentials.from_service_account_file(key_file)
    client = compute_v1.InstancesClient(
        credentials=creds, transport="rest", client_options={"api_endpoint": url}
    )
    name = f"{prefix}live-1"
    body = compute_v1.Instance(
        name=name,
        machine_type=f"zones/{zone}/machineTypes/e2-micro",
        disks=[
            compute_v1.AttachedDisk(
                boot=True,
                initialize_params=compute_v1.AttachedDiskInitializeParams(
                    source_image="projects/debian-cloud/global/images/family/debian-12",
                    disk_size_gb=10,
                ),
            )
        ],
    )
    op = client.insert(project=project, zone=zone, instance_resource=body)
    print("insert: done" if op.status == compute_v1.Operation.Status.DONE else "insert: not done")
    got = client.get(project=project, zone=zone, instance=name)
    print(f"get: {got.status}")
    names = [item.name for item in client.list(project=project, zone=zone)]
    print("list: shows it" if name in names else "list: missing")
    client.stop(project=project, zone=zone, instance=name)
    print(f"stop: {client.get(project=project, zone=zone, instance=name).status}")
    client.start(project=project, zone=zone, instance=name)
    print(f"start: {client.get(project=project, zone=zone, instance=name).status}")
    client.delete(project=project, zone=zone, instance=name)
    print("delete: done")
    return 0


if __name__ == "__main__":
    sys.exit(main())
