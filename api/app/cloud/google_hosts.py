"""Which Google API a call is for, when its Host header names one.

Google's APIs share some paths, and this server answers all of them on one address. A client that
reaches the server at a name such as `firestore.localhost:8200` or `secretmanager.localhost` sends
its calls to that API only: the name is the one the API has at googleapis.com, without the dot and
the rest. A Host that names none of these APIs keeps the fixed rule of each shared path, which each
part's claims and serve functions follow (tests/cloud/test_services_claims.py lists them).
"""

from collections.abc import Mapping

# The Google APIs whose calls this server answers, by their googleapis.com names. `redis` is
# Memorystore's name there, and `run` is Cloud Run's.
NAMES = frozenset(
    {
        "aiplatform",
        "apigateway",
        "bigtable",
        "bigtableadmin",
        "certificatemanager",
        "cloudbuild",
        "cloudfunctions",
        "cloudtasks",
        "compute",
        "dns",
        "firestore",
        "identitytoolkit",
        "logging",
        "monitoring",
        "pubsub",
        "redis",
        "run",
        "secretmanager",
        "sqladmin",
    }
)


def named(headers: Mapping[str, str]) -> str | None:
    """The Google API that the Host header names, such as `firestore` for firestore.localhost."""
    label, dot, _ = headers.get("host", "").partition(".")
    return label if dot and label in NAMES else None


def only(headers: Mapping[str, str], *apis: str) -> bool:
    """Whether a part of these APIs may claim the call: a Host that names no Google API allows
    it, and a Host that names one allows it only when that API is one of `apis`."""
    name = named(headers)
    return name is None or name in apis
