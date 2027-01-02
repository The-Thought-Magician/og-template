# The cloud's client is not in the project, so its imports are not checked.
# pyright: reportMissingImports=false, reportMissingModuleSource=false
"""Oracle Functions through the official OCI Python SDK, against our own server. Run by hand, once,
at the end.

Set OCI_CONFIG_FILE to a config file whose endpoint is our server's address and whose key is a key
of ours made with `--functions PREFIX`. Nothing here talks to a real Oracle account. Each name
starts with the prefix, so the key may use it. A container function needs CLOUD_RUN_CONTAINERS=true
on the server, and ORACLE_FUNCTION_IMAGE: an image on this machine that answers a POST to / on port
8080 with the body it was sent.
"""

import os
import sys
import uuid

import oci

PREFIX = "fn-live-"
IMAGE = os.environ["ORACLE_FUNCTION_IMAGE"]


def main() -> int:
    config = oci.config.from_file(os.environ.get("OCI_CONFIG_FILE", "live.oci.config"))
    endpoint = os.environ["ORACLE_FUNCTIONS_ENDPOINT"]
    compartment = os.environ["OCI_COMPARTMENT_ID"]
    management = oci.functions.FunctionsManagementClient(config, service_endpoint=endpoint)
    name = PREFIX + uuid.uuid4().hex[:8]

    app = management.create_application(
        oci.functions.models.CreateApplicationDetails(
            compartment_id=compartment, display_name=name, config={"LIVE": "1"}
        )
    ).data
    print("application created, state", app.lifecycle_state)
    apps = management.list_applications(compartment_id=compartment, display_name=name).data
    assert [item.id for item in apps] == [app.id], "the new application is listed once"

    try:
        fn = management.create_function(
            oci.functions.models.CreateFunctionDetails(
                display_name=name + "-fn",
                application_id=app.id,
                source_details=oci.functions.models.CreateContainerImageFunctionSourceDetails(
                    image=IMAGE
                ),
                memory_in_mbs=128,
                timeout_in_seconds=30,
            )
        ).data
        print("function created, state", fn.lifecycle_state)
        invoke = oci.functions.FunctionsInvokeClient(config, service_endpoint=fn.invoke_endpoint)
        answer = invoke.invoke_function(fn.id, invoke_function_body=b"ping", fn_invoke_type="sync")
        assert answer.data.content == b"ping", "the function answers with what it was sent"
        print("invoke answered with", len(answer.data.content), "bytes")
        management.delete_function(fn.id)
    finally:
        # The application goes only when it has no function left: the ones made here go first.
        for item in management.list_functions(application_id=app.id).data:
            management.delete_function(item.id)
        management.delete_application(app.id)
    print("done")
    return 0


if __name__ == "__main__":
    sys.exit(main())
