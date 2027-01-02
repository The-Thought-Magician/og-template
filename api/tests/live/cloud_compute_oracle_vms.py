# The cloud's client is not in the project, so its imports are not checked.
# pyright: reportMissingImports=false, reportMissingModuleSource=false
"""Runs the official Oracle Cloud Infrastructure Python SDK (oci, Core compute client) against a
running server.

It prints each check that passed. It is not part of the test run, and it runs once, at the end of
the list.
The server must have ORACLE_VMS_ENABLED=true, CLOUD_RUN_CONTAINERS=true and an image in
ORACLE_VMS_IMAGES. Set these first:

    OCI_VMS_URL          the server address, for example http://127.0.0.1:8200
    OCI_VMS_CONFIG       the SDK config file that the key of this machine is in
    OCI_VMS_COMPARTMENT  the compartment id the key uses
    OCI_VMS_IMAGE        the image OCID in ORACLE_VMS_IMAGES
    OCI_VMS_SUBNET       any subnet id; no address is given from it
"""

import os
import sys

import oci


def main() -> int:
    config = oci.config.from_file(os.environ["OCI_VMS_CONFIG"])
    client = oci.core.ComputeClient(config, service_endpoint=os.environ["OCI_VMS_URL"])
    details = oci.core.models.LaunchInstanceDetails(
        compartment_id=os.environ["OCI_VMS_COMPARTMENT"],
        display_name="app-live-1",
        shape="VM.Standard.E4.Flex",
        shape_config=oci.core.models.LaunchInstanceShapeConfigDetails(ocpus=1, memory_in_gbs=1),
        image_id=os.environ["OCI_VMS_IMAGE"],
        create_vnic_details=oci.core.models.CreateVnicDetails(
            subnet_id=os.environ["OCI_VMS_SUBNET"]
        ),
    )
    made = client.launch_instance(details).data
    print(f"launch: {made.lifecycle_state}")
    print(f"get: {client.get_instance(made.id).data.lifecycle_state}")
    client.instance_action(made.id, "STOP")
    print(f"stop: {client.get_instance(made.id).data.lifecycle_state}")
    client.instance_action(made.id, "START")
    print(f"start: {client.get_instance(made.id).data.lifecycle_state}")
    client.terminate_instance(made.id)
    print("terminate: done")
    return 0


if __name__ == "__main__":
    sys.exit(main())
