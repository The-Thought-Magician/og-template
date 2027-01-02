"""The hand-off of a 1st gen run (a deploy, a call, an event or a webhook) to its runner.

The server sets the runner once at start, as it does for the 2nd gen builds. With no runner a run is
refused before its row is kept, so no run is left QUEUED with nothing to run it. The call that makes
the run calls `handoff` inside its own transaction; the runner waits for that transaction to end.
"""

from __future__ import annotations

from typing import Protocol

from app.cloud.call import Refused

OFF = (
    "Functions need the container service, which is not started on this server: set "
    "CLOUD_RUN_CONTAINERS=true."
)


class Runner(Protocol):
    def start(self, run_id: str) -> None: ...

    async def wait(self, run_id: str, seconds: float) -> None: ...


_runner: Runner | None = None


def set_runner(runner: Runner | None) -> None:
    """Set once by the server at start. None turns 1st gen runs off."""
    global _runner
    _runner = runner


def current_runner() -> Runner | None:
    return _runner


def handoff(run_id: str) -> None:
    """Gives the run to the runner. Raises a refusal, which undoes the call, when there is none."""
    if _runner is None:
        raise Refused("FAILED_PRECONDITION", OFF, 400)
    _runner.start(run_id)
