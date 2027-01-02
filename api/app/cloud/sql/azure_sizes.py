"""The sizes, names, passwords and parameters this server accepts for the Azure SQL calls.

A size Azure names that we cannot run is refused, never accepted and ignored. The memory numbers
for the sizes are this server's own limits, chosen near Azure's cache sizes; they are not Azure's
published numbers (see docs/cloud/sql-azure.md, "Not confirmed").
"""

import re
from dataclasses import dataclass

from app.cloud.call import Refused

POSTGRES_VERSIONS = frozenset({"16", "17"})
REDIS_VERSIONS = frozenset({"6.0", "latest"})
ENTERPRISE_VERSIONS = frozenset({"7.2", "latest"})

# Azure's name for the size, then (tier, CPUs, memory in MB) of this server's container.
POSTGRES_SKUS = {
    "Standard_B1ms": ("Burstable", 1, 2048),
    "Standard_B2s": ("Burstable", 2, 4096),
    "Standard_D2ds_v5": ("GeneralPurpose", 2, 8192),
    "Standard_D4ds_v5": ("GeneralPurpose", 4, 16384),
}
# Basic and Standard are family C, Premium is family P. The memory is in MB, per capacity.
REDIS_FAMILY = {"Basic": "C", "Standard": "C", "Premium": "P"}
REDIS_MEMORY_MB = {
    "C0": 250,
    "C1": 1024,
    "C2": 2560,
    "C3": 6144,
    "C4": 13312,
    "C5": 26624,
    "C6": 53248,
    "P1": 6144,
    "P2": 13312,
    "P3": 26624,
    "P4": 53248,
    "P5": 120000,
}
# Managed Redis sizes this server runs, as Balanced tiers. The Enterprise tiers need Redis
# Enterprise software, which is not here.
ENTERPRISE_MEMORY_MB = {
    "Balanced_B0": 512,
    "Balanced_B1": 1024,
    "Balanced_B3": 3072,
    "Balanced_B5": 6144,
}
REDIS_POLICIES = frozenset(
    {
        "volatile-lru",
        "allkeys-lru",
        "volatile-random",
        "allkeys-random",
        "volatile-ttl",
        "noeviction",
    }
)
EVICTION_POLICIES = frozenset(
    {"VolatileLRU", "AllKeysLRU", "VolatileLFU", "AllKeysLFU", "NoEviction"}
)

SERVER_NAME = re.compile(r"[a-z0-9](?:[a-z0-9-]{1,61})[a-z0-9]")
CACHE_NAME = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61})[A-Za-z0-9]")
DATABASE_NAME = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_-]{0,62}")
LOGIN = re.compile(r"[a-z_][a-z0-9_]{0,62}")
# Names a Postgres admin login may not take, as Azure refuses them (the list is partly Azure's).
RESERVED_LOGINS = frozenset(
    {"admin", "administrator", "root", "guest", "public", "azure_superuser", "azure_pg_admin"}
)


@dataclass(frozen=True)
class Parameter:
    """A whole-number Postgres parameter: its range and Postgres's own default (in the units
    Postgres shows, such as kB for work_mem)."""

    low: int
    high: int
    default: int


# The Postgres parameters a client may set. Each is passed as `-c name=value` when the
# container starts, so a change restarts the container (the data is kept). Defaults are
# Postgres's documented defaults, see docs/cloud/sql-azure.md.
POSTGRES_PARAMETERS: dict[str, Parameter] = {
    "max_connections": Parameter(10, 500, 100),
    "work_mem": Parameter(64, 1048576, 4096),
    "statement_timeout": Parameter(0, 2147483647, 0),
    "idle_in_transaction_session_timeout": Parameter(0, 2147483647, 0),
    "log_min_duration_statement": Parameter(-1, 2147483647, -1),
}


def check_login(login: str) -> None:
    if not LOGIN.fullmatch(login) or login in RESERVED_LOGINS:
        raise Refused("InvalidParameter", "The administrator login name is not allowed.")


def check_password(password: str) -> None:
    """Azure's rule: 8 to 128 characters of three of the four kinds: upper, lower, digit, other."""
    if not 8 <= len(password) <= 128 or not all(" " <= char <= "~" for char in password):
        raise Refused(
            "PasswordNotComplex",
            "The password must be 8 to 128 printable characters.",
        )
    kinds = {
        "upper"
        if char.isupper()
        else "lower"
        if char.islower()
        else "digit"
        if char.isdigit()
        else "other"
        for char in password
    }
    if len(kinds) < 3:
        raise Refused(
            "PasswordNotComplex",
            "The password must use three of: upper case, lower case, digits, other characters.",
        )


def postgres_sku(name: str, tier: str) -> tuple[int, int]:
    """CPUs and memory of a Postgres size. Raises Refused for a size or tier we do not run."""
    found = POSTGRES_SKUS.get(name)
    if found is None:
        raise Refused("NotSupported", f"The size '{name}' is not available on this server.")
    if found[0] != tier:
        raise Refused("InvalidParameter", f"The size '{name}' belongs to tier '{found[0]}'.")
    return found[1], found[2]


def redis_memory(sku: dict[str, object]) -> int:
    """Memory of a Redis cache from its sku, such as {"name": "Standard", "family": "C",
    "capacity": 1}. Raises Refused for a sku we do not run."""
    name = str(sku.get("name", ""))
    family = str(sku.get("family", ""))
    capacity = sku.get("capacity")
    if name not in REDIS_FAMILY or REDIS_FAMILY[name] != family:
        raise Refused("NotSupported", "The Redis sku name and family do not go together.")
    if not isinstance(capacity, int) or isinstance(capacity, bool):
        raise Refused("InvalidParameter", "The Redis capacity must be a whole number.")
    key = f"{family}{capacity}"
    if key not in REDIS_MEMORY_MB:
        raise Refused("NotSupported", f"The Redis size '{key}' is not available on this server.")
    return REDIS_MEMORY_MB[key]


def enterprise_memory(sku_name: str) -> int:
    found = ENTERPRISE_MEMORY_MB.get(sku_name)
    if found is None:
        raise Refused(
            "NotSupported",
            f"The size '{sku_name}' needs Redis Enterprise software, which this server does not "
            "have.",
        )
    return found


def check_choice(value: object, allowed: frozenset[str], what: str) -> str:
    if not isinstance(value, str) or value not in allowed:
        raise Refused("InvalidParameter", f"The {what} '{value}' is not available on this server.")
    return value


def check_parameter(name: str, value: object) -> str:
    """The value of a Postgres parameter as the server will pass it, or a refusal."""
    spec = POSTGRES_PARAMETERS.get(name)
    if spec is None:
        raise Refused("ParameterNotAvailable", f"The parameter '{name}' is not available here.")
    if not isinstance(value, str) or not re.fullmatch(r"-?\d{1,10}", value):
        raise Refused("InvalidParameter", f"The value of '{name}' must be a whole number.")
    number = int(value)
    if not spec.low <= number <= spec.high:
        raise Refused(
            "InvalidParameter", f"The value of '{name}' must be {spec.low} to {spec.high}."
        )
    return str(number)
