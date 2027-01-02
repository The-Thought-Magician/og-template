# The cloud's client is not in the project, so its imports are not checked.
# pyright: reportMissingImports=false, reportMissingModuleSource=false
"""Live check of the Azure container and machine calls with the official Azure management clients.

Run by hand, once, at the end, with CLOUD_AZURE_CONTAINERS=true, CLOUD_AZURE_VMS=true and
CLOUD_RUN_CONTAINERS=true.
It needs the image `alpine:3.20` already on this machine (pulled by the owner first) and a token
from our own
sign-in. It prints one line per step, and never prints the token.

Environment: AZURE_ARM_URL (our address), AZURE_ARM_TOKEN (the bearer token), AZURE_SUBSCRIPTION_ID
(any UUID),
CLOUD_AZURE_VMS_IMAGES (must map "canonical/ubuntu/24_04" to "alpine:3.20" for the machine step).
"""

import os
from collections.abc import Callable
from datetime import UTC, datetime, timedelta

from azure.core.credentials import AccessToken
from azure.core.exceptions import HttpResponseError
from azure.mgmt.appcontainers import ContainerAppsAPIClient
from azure.mgmt.compute import ComputeManagementClient
from azure.mgmt.containerinstance import ContainerInstanceManagementClient
from azure.mgmt.containerinstance.models import (
    Container,
    ContainerGroup,
    ContainerPort,
    IpAddress,
    Port,
    ResourceRequests,
    ResourceRequirements,
)

RG = "live-rg"
LOCATION = "westeurope"
IMAGE = "alpine:3.20"


class StaticToken:
    """Hands our token to the client. The client asks for one per call; ours does not expire
    here."""

    def __init__(self, token: str) -> None:
        self._token = token

    def get_token(self, *scopes: str, **kwargs: object) -> AccessToken:
        return AccessToken(self._token, int((datetime.now(UTC) + timedelta(hours=1)).timestamp()))


def step(name: str, action: Callable[[], object]) -> object:
    try:
        result = action()
    except HttpResponseError as error:
        print(f"FAIL {name}: {error.error.code if error.error else error.status_code}")
        raise
    print(f"OK   {name}")
    return result


def main() -> None:
    url = os.environ["AZURE_ARM_URL"]
    sub = os.environ["AZURE_SUBSCRIPTION_ID"]
    cred = StaticToken(os.environ["AZURE_ARM_TOKEN"])

    groups = ContainerInstanceManagementClient(cred, sub, base_url=url)
    step(
        "container group create",
        lambda: groups.container_groups.begin_create_or_update(
            RG,
            "live-web",
            ContainerGroup(
                location=LOCATION,
                os_type="Linux",
                restart_policy="Never",
                containers=[
                    Container(
                        name="web",
                        image=IMAGE,
                        command=["sleep", "600"],
                        ports=[ContainerPort(port=80)],
                        resources=ResourceRequirements(
                            requests=ResourceRequests(cpu=0.5, memory_in_gb=0.25)
                        ),
                    )
                ],
                ip_address=IpAddress(type="Private", ports=[Port(protocol="TCP", port=80)]),
            ),
        ).result(),
    )
    step("container group get", lambda: groups.container_groups.get(RG, "live-web"))
    step("container group logs", lambda: groups.containers.list_logs(RG, "live-web", "web"))
    step("container group stop", lambda: groups.container_groups.stop(RG, "live-web"))
    step(
        "container group start",
        lambda: groups.container_groups.begin_start(RG, "live-web").result(),
    )
    try:
        groups.containers.execute_command(
            RG, "live-web", "web", {"command": "id", "terminal_size": {"rows": 10, "cols": 80}}
        )
        print("FAIL exec: was accepted, but it is not built here")
    except HttpResponseError as error:
        print(f"OK   exec refused: {error.error.code if error.error else error.status_code}")
    step(
        "container group delete",
        lambda: groups.container_groups.begin_delete(RG, "live-web").result(),
    )

    apps = ContainerAppsAPIClient(cred, sub, base_url=url)
    env_id = (
        f"/subscriptions/{sub}/resourceGroups/{RG}/providers/Microsoft.App/"
        "managedEnvironments/live-env"
    )
    step(
        "managed environment create",
        lambda: apps.managed_environments.begin_create_or_update(
            RG,
            "live-env",
            {"location": LOCATION, "properties": {"appLogsConfiguration": {"destination": "none"}}},
        ).result(),
    )
    step(
        "container app create",
        lambda: apps.container_apps.begin_create_or_update(
            RG,
            "live-api",
            {
                "location": LOCATION,
                "properties": {
                    "managedEnvironmentId": env_id,
                    "configuration": {
                        "ingress": {"external": False, "targetPort": 8080},
                        "secrets": [{"name": "db", "value": "pw"}],
                    },
                    "template": {
                        "containers": [
                            {
                                "name": "api",
                                "image": IMAGE,
                                "command": ["sleep", "600"],
                                "resources": {"cpu": 0.5, "memory": "512Mi"},
                                "env": [{"name": "DB", "secretRef": "db"}],
                            }
                        ],
                        "scale": {"minReplicas": 1, "maxReplicas": 1},
                    },
                },
            },
        ).result(),
    )
    step("container app list secrets", lambda: apps.container_apps.list_secrets(RG, "live-api"))
    step("container app stop", lambda: apps.container_apps.begin_stop(RG, "live-api").result())
    step("container app start", lambda: apps.container_apps.begin_start(RG, "live-api").result())
    step("container app delete", lambda: apps.container_apps.begin_delete(RG, "live-api").result())
    step(
        "managed environment delete",
        lambda: apps.managed_environments.begin_delete(RG, "live-env").result(),
    )

    compute = ComputeManagementClient(cred, sub, base_url=url)
    step(
        "machine create",
        lambda: compute.virtual_machines.begin_create_or_update(
            RG,
            "live-box",
            {
                "location": LOCATION,
                "properties": {
                    "hardwareProfile": {"vmSize": "Standard_B1s"},
                    "storageProfile": {
                        "imageReference": {
                            "publisher": "canonical",
                            "offer": "ubuntu",
                            "sku": "24_04",
                            "version": "latest",
                        },
                        "osDisk": {"createOption": "FromImage"},
                    },
                    "osProfile": {"computerName": "box", "adminUsername": "dev"},
                    "networkProfile": {"networkInterfaces": []},
                },
            },
        ).result(),
    )
    step("machine instance view", lambda: compute.virtual_machines.instance_view(RG, "live-box"))
    step(
        "machine power off",
        lambda: compute.virtual_machines.begin_power_off(RG, "live-box").result(),
    )
    step("machine start", lambda: compute.virtual_machines.begin_start(RG, "live-box").result())
    step(
        "machine deallocate",
        lambda: compute.virtual_machines.begin_deallocate(RG, "live-box").result(),
    )
    step("machine delete", lambda: compute.virtual_machines.begin_delete(RG, "live-box").result())


if __name__ == "__main__":
    main()
