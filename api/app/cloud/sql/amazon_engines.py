"""The engines the SQL calls run, and how an instance becomes a container.

RDS runs Postgres only. ElastiCache runs Valkey only. Any other engine is refused with a plain
sentence. Each version is a fixed image tag; an unlisted version is refused. Settings a client may
change are an allowlist with their ranges, and each one becomes a fixed argument, never a shell
line: the Valkey start script reads its arguments from "$@".
"""

import re
from dataclasses import dataclass
from typing import Final

from app.cloud.call import Refused

RDB_FILE: Final = "/data/dump.rdb"
POSTGRES_DUMP_PATH: Final = "/tmp/restore.dump"
# Memory of each size name, in megabytes. The container gets this limit.
CLASS_MB: Final[dict[str, int]] = {
    "db.t3.micro": 1024,
    "db.t3.small": 2048,
    "db.t3.medium": 4096,
    "db.t3.large": 8192,
    "cache.t3.micro": 1024,
    "cache.t3.small": 2048,
    "cache.t3.medium": 4096,
}
CPUS: Final = 1.0
# Postgres data and Valkey data are both kept in a volume of ours, so a stop keeps them.
POSTGRES_VERSION_IMAGE: Final[dict[str, str]] = {
    "16": "postgres:16-alpine",
    "17": "postgres:17-alpine",
}
VALKEY_VERSION_IMAGE: Final[dict[str, str]] = {
    "8.0": "valkey/valkey:8.0-alpine",
    "8.1": "valkey/valkey:8.1-alpine",
}
# Allowed settings, each with its range (integers) or its words (enum). Anything else is refused.
POSTGRES_SETTINGS: Final[dict[str, tuple[int, int]]] = {
    "max_connections": (5, 1000),
    "statement_timeout": (0, 2147483647),
    "idle_in_transaction_session_timeout": (0, 2147483647),
    "log_min_duration_statement": (-1, 2147483647),
}
VALKEY_SETTINGS: Final[dict[str, tuple[int, int]]] = {
    "maxclients": (1, 65000),
    "timeout": (0, 86400),
    "hz": (1, 500),
}
VALKEY_WORDS: Final[dict[str, frozenset[str]]] = {
    "maxmemory-policy": frozenset(
        {
            "noeviction",
            "allkeys-lru",
            "volatile-lru",
            "allkeys-random",
            "volatile-random",
            "volatile-ttl",
            "allkeys-lfu",
            "volatile-lfu",
        }
    ),
}
FAMILY = {"rds": re.compile(r"postgres(16|17)"), "elasticache": re.compile(r"valkey8")}
NAME = re.compile(r"[a-z][a-z0-9]*(-[a-z0-9]+)*")


@dataclass(frozen=True)
class Engine:
    kind: str
    name: str
    versions: dict[str, str]
    data_path: str
    port: int
    default_version: str


POSTGRES = Engine("rds", "postgres", POSTGRES_VERSION_IMAGE, "/var/lib/postgresql/data", 5432, "17")
VALKEY = Engine("elasticache", "valkey", VALKEY_VERSION_IMAGE, "/data", 6379, "8.1")
ENGINES: Final[dict[str, dict[str, Engine]]] = {
    "rds": {"postgres": POSTGRES},
    "elasticache": {"valkey": VALKEY},
}
REFUSED_ENGINE = {
    "rds": "This server runs Postgres for RDS only, so this engine is not run here.",
    "elasticache": "This server runs Valkey only; Redis is not run here.",
}


def engine_for(kind: str, engine: str) -> Engine:
    found = ENGINES[kind].get(engine)
    if found is None:
        raise Refused("InvalidParameterValue", f"{engine}: {REFUSED_ENGINE[kind]}", 400)
    return found


def version_for(engine: Engine, version: str | None) -> str:
    """No version means the default. Otherwise the version must be one this server has an image
    for."""
    if version is None or version == "":
        return engine.default_version
    if version not in engine.versions:
        known = ", ".join(sorted(engine.versions))
        raise Refused(
            "InvalidParameterCombination",
            f"Engine version {version} is not run here; this server has {known}.",
            400,
        )
    return version


def memory_for(instance_class: str) -> int:
    found = CLASS_MB.get(instance_class)
    if found is None:
        known = ", ".join(sorted(CLASS_MB))
        raise Refused(
            "InvalidParameterValue",
            f"{instance_class} is not a size this server runs; it runs {known}.",
            400,
        )
    return found


def family_ok(kind: str, family: str) -> None:
    if FAMILY[kind].fullmatch(family) is None:
        raise Refused("InvalidParameterValue", f"{family} is not a family this server has.", 400)


def setting(kind: str, name: str, value: str) -> str:
    """One allowed setting, checked. A name not on the list, or a value out of range, is refused."""
    if kind == "rds":
        bounds = POSTGRES_SETTINGS.get(name)
        numbers: tuple[int, int] | None = bounds
        words: frozenset[str] | None = None
    else:
        numbers = VALKEY_SETTINGS.get(name)
        words = VALKEY_WORDS.get(name)
    if numbers is None and words is None:
        raise Refused("InvalidParameterValue", f"{name} is not a setting this server changes.", 400)
    if words is not None and value in words:
        return value
    if numbers is not None and re.fullmatch(r"-?[0-9]{1,10}", value):
        if numbers[0] <= int(value) <= numbers[1]:
            return value
    raise Refused("InvalidParameterValue", f"{name} must be a value this server allows.", 400)


def postgres_args(parameters: dict[str, str]) -> tuple[str, ...]:
    """`postgres -c name=value` pairs, sorted so the same settings always give the same command."""
    args: list[str] = ["postgres"]
    for name in sorted(parameters):
        args += ["-c", f"{name}={parameters[name]}"]
    return tuple(args)


def valkey_args(parameters: dict[str, str], memory_mb: int) -> tuple[str, ...]:
    """The valkey-server arguments. The password is not here: it reaches the server through its
    environment."""
    args: list[str] = ["--maxmemory", f"{memory_mb * 3 // 4}mb", "--port", "6379"]
    for name in sorted(parameters):
        args += [f"--{name}", parameters[name]]
    return tuple(args)


def free_port(low: int, high: int, used: set[int], kind: str) -> int:
    for port in range(low, high + 1):
        if port not in used:
            return port
    code = "InsufficientDBInstanceCapacity" if kind == "rds" else "InsufficientCacheClusterCapacity"
    raise Refused(code, "No port is free on this server for a new instance.", 400)


def check_storage(storage_gb: int | None) -> int | None:
    """Postgres only. Sizes from 20 to 1024 gigabytes; a larger size is refused."""
    if storage_gb is None:
        return None
    if not 20 <= storage_gb <= 1024:
        raise Refused(
            "InvalidParameterValue",
            "AllocatedStorage must be from 20 to 1024 gigabytes on this server.",
            400,
        )
    return storage_gb


def check_name(name: str, code: str) -> str:
    if NAME.fullmatch(name) is None or len(name) > 63:
        raise Refused(code, f"{name} is not a name this server accepts.", 400)
    return name
