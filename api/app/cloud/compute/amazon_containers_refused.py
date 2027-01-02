"""The ECS operations this machine does not serve. Each one is refused by name, in ECS's error
shape.

The names come from amazon_containers_ecs_names.py, so an operation that is added to ECS later is
still known here, and is refused until it is served.
"""

from app.cloud.call import Refused

# The first rule whose text is in the operation's name gives the reason, in a plain sentence.
RULES: tuple[tuple[str, str], ...] = (
    ("Daemon", "daemons need ECS's agent on each host, which this machine does not run."),
    ("ExpressGateway", "express gateway services are not served on this machine."),
    ("Gateway", "gateways are not served on this machine."),
    (
        "CapacityProvider",
        "capacity providers choose EC2 or Fargate hosts, which this machine does not have.",
    ),
    ("ContainerInstance", "container instances are not served: tasks run on this machine only."),
    ("ContainerAgent", "the container agent is not served: there is no agent on this machine."),
    ("Attribute", "attributes of container instances are not served on this machine."),
    ("Submit", "the agent's state calls are not served: there is no agent on this machine."),
    ("Discover", "the agent's poll endpoint is not served: there is no agent on this machine."),
    ("AccountSetting", "account settings are not kept on this machine."),
    (
        "TaskSet",
        "task sets are not served: a service stops the old tasks before it starts new ones.",
    ),
    (
        "ServiceDeployment",
        "service deployments are not kept: a service changes its tasks in one step.",
    ),
    ("ServiceRevisions", "service revisions are not kept on this machine."),
    (
        "PrimaryTaskSet",
        "task sets are not served: a service stops the old tasks before it starts new ones.",
    ),
    (
        "ContinueServiceDeployment",
        "service deployments are not kept: a service changes its tasks in one step.",
    ),
    ("ServicesByNamespace", "service discovery namespaces are not served on this machine."),
    ("TaskProtection", "task protection is not served: no scheduler stops tasks here."),
    ("ExecuteCommand", "running a command inside a task is not served on this machine."),
    ("ClusterCapacityProviders", "capacity providers are not served on this machine."),
    ("Cluster", "cluster settings are not served on this machine: create a new cluster instead."),
    ("StartTask", "starting a task on a container instance is not served: use RunTask."),
)
DEFAULT = "this part of ECS needs a service this machine does not have."


def reason_for(op: str) -> str:
    """The plain sentence for an operation that is known to ECS but not served here."""
    return next((why for needle, why in RULES if needle in op), DEFAULT)


def refusal(op: str) -> Refused:
    return Refused(
        "UnsupportedFeatureException", f"{op} is not served on this machine: {reason_for(op)}", 400
    )
