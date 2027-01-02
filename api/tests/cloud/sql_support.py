"""Helpers of the SQL tests: a fake container driver, and a client that signs like the SDK signs.

The fake driver answers like the real one and records each call, so no Docker is touched.
"""

import json
from dataclasses import dataclass, field
from datetime import UTC, datetime

import httpx
from cryptography.hazmat.primitives.asymmetric import rsa

# Registers the tables of this part on Base, so the test database has them.
import app.cloud.sql.tables_oracle  # noqa: F401
from app.cloud.containers.driver import ExecResult, JobResult, Started
from app.cloud.containers.errors import ContainerError, ContainerRefused
from app.cloud.containers.spec import ContainerSpec

from .secrets_support import body_digest, http_date, oci_signature

KEY = "ocid1.tenancy.oc1..aaa/ocid1.user.oc1..bbb/aa:bb:cc:dd:ee:ff:00:11:22:33:44:55:66:77:88:99"
COMPARTMENT = "ocid1.compartment.oc1..comp"
HASH = "ab" * 32


@dataclass
class FakeDriver:
    """Answers like the container driver. `refuse` makes the next run refused with that sentence."""

    calls: list[tuple[str, ...]] = field(default_factory=list)
    # Each command with its environment, as the driver got them: a password is checked here, not in
    # calls.
    execs: list[tuple[list[str], dict[str, str]]] = field(default_factory=list)
    refuse: str | None = None
    # Makes the next run or command fail, not refused: the caller sees the failure's sentence.
    failure: str | None = None
    output: str = ""
    exit_code: int = 0

    async def volume_create(self, name: str, size_mb: int) -> None:
        self.calls.append(("volume_create", name, str(size_mb)))

    async def volume_remove(self, name: str) -> None:
        self.calls.append(("volume_remove", name))

    async def run(self, spec: ContainerSpec) -> Started:
        if self.refuse is not None:
            raise ContainerRefused(self.refuse)
        if self.failure is not None:
            raise ContainerError(self.failure)
        name = spec.name
        self.calls.append(("run", name, spec.image))
        return Started(
            id=f"cid-{len(self.calls)}", name=name, network="net", ports=dict(spec.ports)
        )

    async def start(self, ref: str) -> None:
        self.calls.append(("start", ref))

    async def stop(self, ref: str, grace_s: int = 10) -> None:
        self.calls.append(("stop", ref))

    async def remove(self, ref: str) -> None:
        self.calls.append(("remove", ref))

    async def execute(
        self,
        ref: str,
        command: list[str],
        timeout_s: int = 60,
        *,
        env: dict[str, str] | None = None,
    ) -> ExecResult:
        self.calls.append(("execute", ref, *command))
        self.execs.append((list(command), dict(env or {})))
        if self.failure is not None:
            raise ContainerError(self.failure)
        # valkey-cli SAVE answers OK; `stat` of a helper's file prints the size, given as `output`.
        return ExecResult(
            exit_code=self.exit_code, output="OK" if "SAVE" in command else self.output
        )

    async def run_job(self, spec: ContainerSpec, timeout_s: int = 300) -> JobResult:
        """A helper container: it runs to its end, and `stat` prints `output`."""
        command = list(spec.command)
        self.calls.append(("job", spec.name, *command))
        output = self.output if "stat" in command else ""
        return JobResult(exit_code=self.exit_code, output=output, timed_out=False)


@dataclass
class Api:
    """Signs each request with the key's private key, as the official client does."""

    http: httpx.AsyncClient
    private: rsa.RSAPrivateKey
    key: str

    async def send(
        self,
        method: str,
        path: str,
        body: object = None,
        *,
        query: str = "",
    ) -> httpx.Response:
        raw = b"" if body is None else json.dumps(body).encode()
        target = path + (f"?{query}" if query else "")
        sent = signed(self.private, self.key, method, target, raw)
        return await self.http.request(method, target, content=raw, headers=sent)


def signed(
    private: rsa.RSAPrivateKey, key: str, method: str, target: str, body: bytes
) -> dict[str, str]:
    values = {"date": http_date(datetime.now(UTC)), "host": "test"}
    names = ["(request-target)", "date", "host"]
    if method in ("POST", "PUT"):
        values |= {
            "content-length": str(len(body)),
            "content-type": "application/json",
            "x-content-sha256": body_digest(body),
        }
        names += ["content-length", "content-type", "x-content-sha256"]
    lines = [("(request-target)", f"{method.lower()} {target}")]
    lines += [(name, values[name]) for name in names[1:]]
    params = (
        f'version="1",keyId="{key}",algorithm="rsa-sha256",headers="{" ".join(names)}",'
        f'signature="{oci_signature(private, lines)}"'
    )
    return values | {"authorization": f"Signature {params}"}


DATABASE = {
    "compartmentId": COMPARTMENT,
    "dbName": "appdb",
    "displayName": "app-db",
    "adminPassword": "Passw0rd-Long",
    "dbWorkload": "OLTP",
    "computeCount": 1,
    "dataStorageSizeInGBs": 10,
}
CLUSTER = {
    "compartmentId": COMPARTMENT,
    "displayName": "cache-1",
    "softwareVersion": "VALKEY_8_1",
    "nodeMemoryInGBs": 1,
}
USER = {
    "compartmentId": COMPARTMENT,
    "name": "app_user",
    "aclString": "on ~* &* +@all",
    "authenticationMode": {"authenticationType": "PASSWORD", "hashedPasswords": [HASH]},
}
