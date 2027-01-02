# The cloud's client is not in the project, so its imports are not checked.
# pyright: reportMissingImports=false, reportMissingModuleSource=false
"""Runs the official Oracle Cloud Infrastructure Python SDK (oci, Artifacts client) against a
running server.

It prints each check that passed. It is not part of the test run, and it runs once, at the end of
the list.
The server must have ORACLE_REGISTRY_ENABLED=true and ORACLE_REGISTRY_NAMESPACE set. Set these
first:

    OCIR_URL          the server address, for example http://127.0.0.1:8200
    OCIR_CONFIG       the SDK config file that the key of this machine is in
    OCIR_COMPARTMENT  the compartment id the key uses
    OCIR_NAMESPACE    the namespace, the same as ORACLE_REGISTRY_NAMESPACE
    OCIR_PREFIX       the registry name prefix of the key, for example app-
"""

import os
import sys

import oci


def main() -> int:
    config = oci.config.from_file(os.environ["OCIR_CONFIG"])
    client = oci.artifacts.ArtifactsClient(config, service_endpoint=os.environ["OCIR_URL"])
    compartment = os.environ["OCIR_COMPARTMENT"]
    name = f"{os.environ['OCIR_NAMESPACE']}/{os.environ['OCIR_PREFIX']}live"
    made = client.create_container_repository(
        oci.artifacts.models.CreateContainerRepositoryDetails(
            compartment_id=compartment, display_name=name, is_public=False
        )
    ).data
    print(f"create: {made.display_name}")
    print(f"get: {client.get_container_repository(made.id).data.lifecycle_state}")
    listed = client.list_container_repositories(compartment_id=compartment).data
    print(f"list: {any(item.id == made.id for item in listed.items)}")
    updated = client.update_container_repository(
        made.id, oci.artifacts.models.UpdateContainerRepositoryDetails(is_public=True)
    ).data
    print(f"update: public={updated.is_public}")
    client.delete_container_repository(made.id)
    print("delete: done")
    return 0


if __name__ == "__main__":
    sys.exit(main())
