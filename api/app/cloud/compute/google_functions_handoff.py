"""The hand-off of a queued Cloud Build build to its runner.

The server sets the runner once at start. Until then a new build is refused, before its row is kept,
so no build is left QUEUED with nothing to run it. The builds module calls `handoff` inside the
call's
transaction; the runner waits for that transaction to end before it reads the row.
"""

from __future__ import annotations

from typing import Protocol

from app.cloud.call import Refused


class Runner(Protocol):
    def start(self, build_id: str) -> None: ...


_runner: Runner | None = None
OFF = (
    "Builds need the container service, which is not started on this server: set "
    "CLOUD_RUN_CONTAINERS=true."
)


def set_runner(runner: Runner | None) -> None:
    """Set once by the server at start. None turns builds off."""
    global _runner
    _runner = runner


def handoff(build_id: str) -> None:
    """Gives the build to the runner. Raises a refusal, which undoes the call, when there is
    none."""
    if _runner is None:
        raise Refused("FAILED_PRECONDITION", OFF, 400)
    _runner.start(build_id)
