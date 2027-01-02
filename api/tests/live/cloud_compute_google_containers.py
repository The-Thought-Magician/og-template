# The cloud's client is not in the project, so its imports are not checked.
# pyright: reportMissingImports=false, reportMissingModuleSource=false
# The SDK is not installed here, so its objects have no type.
# pyright: reportAttributeAccessIssue=false, reportIndexIssue=false
"""Runs the official Google Cloud Run client (google-cloud-run, REST transport) against a running
server.

It prints each check that passed. It is not part of the test run, and it runs once, at the end of
the list.
The server must have GOOGLE_CONTAINERS_ENABLED=true, CLOUD_RUN_CONTAINERS=true and an image prefix
in
GOOGLE_CONTAINERS_IMAGES. Set these first:

    GCR_RUN_URL        the server address, for example http://127.0.0.1:8200
    GCR_KEY_FILE       the service account file that `key add --cloud google --cloudrun app-`
    printed
    GCR_PREFIX         the name prefix of that key, for example app-

The script makes one service, reads it, lists it, changes its image, reads its revisions, and
deletes it.
"""

import json
import os
import sys

from google.cloud import run_v2
from google.oauth2 import service_account

URL = os.environ["GCR_RUN_URL"].rstrip("/")
KEY_FILE = os.environ["GCR_KEY_FILE"]
PREFIX = os.environ.get("GCR_PREFIX", "app-")
PARENT = "projects/p1/locations/us-central1"
NAME = f"{PARENT}/services/{PREFIX}live"
IMAGE = "docker.io/library/alpine:3.20"
NEWER = "docker.io/library/redis:7-alpine"


def passed(label: str) -> None:
    print(f"ok  {label}")


def main() -> int:
    with open(KEY_FILE, encoding="utf-8") as handle:
        info = json.load(handle)
    # The service account key signs a token for our server's address, as the Google client does for
    # Cloud Run.
    credentials = service_account.Credentials.from_service_account_info(
        info,
        scopes=["https://www.googleapis.com/auth/cloud-platform"],
    ).with_always_use_jwt_access(True)
    client = run_v2.ServicesClient(
        credentials=credentials,
        transport="rest",
        client_options={"api_endpoint": URL},
    )
    revisions = run_v2.RevisionsClient(
        credentials=credentials,
        transport="rest",
        client_options={"api_endpoint": URL},
    )
    service = run_v2.Service(
        template=run_v2.RevisionTemplate(containers=[run_v2.Container(image=IMAGE)])
    )
    created = client.create_service(
        parent=PARENT, service=service, service_id=f"{PREFIX}live"
    ).result()
    passed(f"create a service: {created.name}")
    got = client.get_service(name=NAME)
    assert got.name == NAME, got.name
    passed("read it back by name")
    listed = [s.name for s in client.list_services(parent=PARENT)]
    assert NAME in listed, listed
    passed("list shows it")
    service.template.containers[0].image = NEWER
    service.name = NAME
    changed = client.update_service(service=service).result()
    assert changed.template.containers[0].image == NEWER
    passed("change the image: a new revision")
    kept = list(revisions.list_revisions(parent=NAME))
    assert len(kept) >= 2, len(kept)
    passed("two revisions are kept")
    client.delete_service(name=NAME).result()
    passed("delete it")
    return 0


if __name__ == "__main__":
    sys.exit(main())
