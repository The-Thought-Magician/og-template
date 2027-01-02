"""Our own sizes, versions and allowed settings for the Google calls.

The numbers are this server's limits for one container, not Google's sizes. Each name Google
uses that is not in a table below is refused, and the refusal says which names are served.
"""

import re
from dataclasses import dataclass

NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_-]{0,62}")
REGION = re.compile(r"[a-z][a-z0-9-]{1,39}")
MAX_PASSWORD = 128
# Postgres names that the server itself owns. Refused for users and databases.
RESERVED_PREFIX = "pg_"


@dataclass(frozen=True)
class Size:
    cpus: float
    memory_mb: int


@dataclass(frozen=True)
class Flag:
    name: str
    kind: str  # "INTEGER" or "STRING"
    low: int = 0
    high: int = 0
    choices: tuple[str, ...] = ()


POSTGRES_IMAGES: dict[str, str] = {
    "POSTGRES_13": "postgres:13",
    "POSTGRES_14": "postgres:14",
    "POSTGRES_15": "postgres:15",
    "POSTGRES_16": "postgres:16",
    "POSTGRES_17": "postgres:17",
    "POSTGRES_18": "postgres:18",
}
VALKEY_IMAGES: dict[str, str] = {
    "VALKEY_7_2": "valkey/valkey:7.2",
    "VALKEY_8_0": "valkey/valkey:8.0",
}
# Postgres 18 moved its data folder one level up in the official image.
POSTGRES_DATA: dict[str, str] = {"POSTGRES_18": "/var/lib/postgresql"}
POSTGRES_DATA_DEFAULT = "/var/lib/postgresql/data"
BACKUP_FOLDER = "/backups"
VALKEY_DATA = "/data"

TIERS: dict[str, Size] = {
    "db-f1-micro": Size(1.0, 614),
    "db-g1-small": Size(1.0, 1740),
    "db-custom-1-3840": Size(1.0, 3840),
    "db-custom-2-7680": Size(2.0, 7680),
    "db-custom-4-15360": Size(4.0, 15360),
    "db-custom-8-30720": Size(8.0, 30720),
}
NODE_TYPES: dict[str, Size] = {
    "SHARED_CORE_NANO": Size(1.0, 1024),
    "CUSTOM_MICRO": Size(1.0, 2048),
    "CUSTOM_MINI": Size(2.0, 4096),
    "STANDARD_SMALL": Size(2.0, 8192),
    "STANDARD_LARGE": Size(4.0, 16384),
}
FLAGS: dict[str, Flag] = {
    "max_connections": Flag("max_connections", "INTEGER", 10, 500),
    "work_mem": Flag("work_mem", "INTEGER", 64, 2097152),
    "log_min_duration_statement": Flag("log_min_duration_statement", "INTEGER", -1, 2147483647),
    "log_statement": Flag("log_statement", "STRING", choices=("none", "ddl", "mod", "all")),
}
VALKEY_CONFIGS: dict[str, Flag] = {
    "maxmemory-policy": Flag(
        "maxmemory-policy",
        "STRING",
        choices=(
            "noeviction",
            "allkeys-lru",
            "volatile-lru",
            "allkeys-random",
            "volatile-random",
            "volatile-ttl",
            "allkeys-lfu",
            "volatile-lfu",
        ),
    ),
    "maxclients": Flag("maxclients", "INTEGER", 1, 65000),
}
# Google's Postgres versions that are not served here are named in the refusal.
POSTGRES_SERVED = tuple(POSTGRES_IMAGES)
