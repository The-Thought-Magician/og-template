"""gRPC for the monitor. The Python client of Cloud Monitoring speaks only gRPC, so the monitor
serves it here, on CLOUD_GRPC_PORT, and 0 (the default) turns it off.

The server listens on 127.0.0.1. When CLOUD_TLS_CERT and CLOUD_TLS_KEY are set, it uses them. A
message is at most 4 MB, and at most 100 calls run at once, as the limits in docs/cloud/monitor.md
say. Message classes are built from tables in `messages.py`, and calls are served by `calls.py`.
"""

from collections.abc import Sequence
from pathlib import Path

import grpc

MAX_MESSAGE = 4 * 1024 * 1024
MAX_CALLS = 100
GRACE = 5.0


def _credentials(cert: str, key: str) -> grpc.ServerCredentials:
    """The TLS credentials of the certificate and key files."""
    return grpc.ssl_server_credentials([(Path(key).read_bytes(), Path(cert).read_bytes())])


async def start(
    port: int,
    handlers: Sequence[grpc.GenericRpcHandler],
    *,
    cert: str | None = None,
    key: str | None = None,
) -> grpc.aio.Server | None:
    """Starts the server on 127.0.0.1:`port`, or returns None when the port is 0."""
    if port == 0:
        return None
    # One of the two without the other would serve the bearer token in plain text, so it is refused.
    if bool(cert) != bool(key):
        raise ValueError("CLOUD_TLS_CERT and CLOUD_TLS_KEY must be set together.")
    server = grpc.aio.server(
        maximum_concurrent_rpcs=MAX_CALLS,
        options=[
            ("grpc.max_receive_message_length", MAX_MESSAGE),
            ("grpc.max_send_message_length", MAX_MESSAGE),
        ],
    )
    server.add_generic_rpc_handlers(tuple(handlers))
    address = f"127.0.0.1:{port}"
    if cert and key:
        credentials = _credentials(cert, key)
        server.add_secure_port(address, credentials)
    else:
        server.add_insecure_port(address)
    await server.start()
    return server


async def stop(server: grpc.aio.Server | None) -> None:
    if server is not None:
        await server.stop(GRACE)
