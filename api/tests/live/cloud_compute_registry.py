# The cloud's client is not in the project, so its imports are not checked.
# pyright: reportMissingImports=false, reportMissingModuleSource=false
# The SDK is not installed here, so its objects have no type.
# pyright: reportAttributeAccessIssue=false, reportIndexIssue=false
"""Live check of the registries with the official clients: boto3 for ECR, and the OCI data plane
with httpx.

Run by the main session at the end, against a server started with scripts/cloud_try.sh.
Nothing here is run
by the tests.
The server address and the keys come from the environment; none is written here. Amazon's own client
only changes
its endpoint; the cloud is not called.
"""

import base64
import hashlib
import os
import uuid

import boto3
import httpx

ENDPOINT = os.environ["REGISTRY_TEST_URL"]
PREFIX = os.environ.get("REGISTRY_TEST_PREFIX", "live/")
NAME = f"{PREFIX}{uuid.uuid4().hex[:8]}"


def ecr() -> object:
    """The official client, pointed at this machine. Only the address and the keys differ from the
    cloud's."""
    return boto3.client(
        "ecr",
        endpoint_url=ENDPOINT,
        region_name=os.environ.get("REGISTRY_TEST_REGION", "us-east-1"),
        aws_access_key_id=os.environ["REGISTRY_TEST_KEY_ID"],
        aws_secret_access_key=os.environ["REGISTRY_TEST_SECRET"],
    )


def main() -> None:
    client = ecr()
    made = client.create_repository(repositoryName=NAME, imageTagMutability="MUTABLE")
    assert made["repository"]["repositoryName"] == NAME
    token = client.get_authorization_token()["authorizationData"][0]
    user, _, password = base64.b64decode(token["authorizationToken"]).decode().partition(":")
    assert user == "AWS" and password
    listed = client.describe_repositories(repositoryNames=[NAME])["repositories"]
    assert [row["repositoryName"] for row in listed] == [NAME]

    # The same token logs in to the OCI data plane: a blob pushed monolithically, then a manifest
    # that names it.
    data = b"layer bytes"
    digest = "sha256:" + hashlib.sha256(data).hexdigest()
    auth = (user, password)
    with httpx.Client(base_url=ENDPOINT, auth=auth, timeout=30) as http:
        assert http.get("/v2/").status_code == 200
        sent = http.post(f"/v2/{NAME}/blobs/uploads/", params={"digest": digest}, content=data)
        assert sent.status_code == 201, sent.text
        config = b"{}"
        config_digest = "sha256:" + hashlib.sha256(config).hexdigest()
        assert (
            http.post(
                f"/v2/{NAME}/blobs/uploads/", params={"digest": config_digest}, content=config
            ).status_code
            == 201
        )
        manifest = (
            '{"schemaVersion":2,"mediaType":"application/vnd.oci.image.manifest.v1+json",'
            f'"config":{{"mediaType":"application/vnd.oci.image.config.v1+json","digest":"{config_digest}","size":{len(config)}}},'
            f'"layers":[{{"mediaType":"application/octet-stream","digest":"{digest}","size":{len(data)}}}]}}'
        ).encode()
        put = http.put(
            f"/v2/{NAME}/manifests/v1",
            content=manifest,
            headers={"content-type": "application/vnd.oci.image.manifest.v1+json"},
        )
        assert put.status_code == 201, put.text
        tags = http.get(f"/v2/{NAME}/tags/list").json()
        assert tags["tags"] == ["v1"]
        images = client.list_images(repositoryName=NAME)["imageIds"]
        assert {"imageDigest": put.headers["Docker-Content-Digest"], "imageTag": "v1"} in images

    client.delete_repository(repositoryName=NAME, force=True)
    print("registry live check passed for", NAME)


if __name__ == "__main__":
    main()
