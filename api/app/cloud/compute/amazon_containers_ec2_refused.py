"""The EC2 actions this machine does not serve. Each one is refused by name, in EC2's error shape.

The names come from amazon_containers_ec2_names.py, so an action that is not in the list is an
InvalidAction, and one that is in the list and not served here is refused with the reason.
"""

from app.cloud.call import Refused

# The first rule whose text is in the action's name gives the reason, in a plain sentence.
RULES: tuple[tuple[str, str], ...] = (
    ("KeyPair", "key pairs are not served on this machine: there is no login to a machine here."),
    (
        "InstanceType",
        "the list of instance types is not served: the sizes are fixed on this machine.",
    ),
    ("Volume", "volumes and attachments are not served: a machine has no disk of its own here."),
    ("Snapshot", "snapshots of disks are not served on this machine."),
    ("Image", "images are not served here: a machine's image is mapped from COMPUTE_VM_IMAGES."),
    ("Spot", "Spot instances are not served on this machine."),
    ("Fleet", "fleets are not served on this machine."),
    (
        "LaunchTemplate",
        "launch templates are not served on this machine: send the run's own fields instead.",
    ),
    ("Reserved", "reserved capacity is not served on this machine."),
    ("CapacityReservation", "capacity reservations are not served on this machine."),
    ("Host", "dedicated hosts are not served on this machine."),
    ("Placement", "placement groups are not served on this machine."),
    ("Vpc", "networks are not served: each machine has its own network here."),
    ("Subnet", "networks are not served: each machine has its own network here."),
    (
        "SecurityGroup",
        "security groups are not served: a machine has no firewall rules of its own here.",
    ),
    ("NetworkInterface", "network interfaces are not served on this machine."),
    ("RouteTable", "networks are not served: each machine has its own network here."),
    ("Route", "networks are not served: each machine has its own network here."),
    ("NetworkAcl", "networks are not served: each machine has its own network here."),
    ("Address", "addresses are not served on this machine: it has no public address."),
    ("Gateway", "gateways are not served on this machine."),
    ("Peering", "peering is not served on this machine."),
    ("Transit", "transit gateways are not served on this machine."),
    ("Flow", "flow logs are not served on this machine."),
    ("Prefix", "prefix lists are not served on this machine."),
    ("Endpoint", "endpoints are not served on this machine."),
    ("Instance", "this change to a machine is not served on this machine."),
)
DEFAULT = "this part of EC2 needs a service this machine does not have."


def reason_for(action: str) -> str:
    """The plain sentence for an action that EC2 has but this machine does not serve."""
    return next((why for needle, why in RULES if needle in action), DEFAULT)


def refusal(action: str) -> Refused:
    return Refused(
        "UnsupportedOperation", f"{action} is not served on this machine: {reason_for(action)}", 400
    )
