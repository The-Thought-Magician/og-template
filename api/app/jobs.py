"""Background jobs: name a function with `job`, queue it with `enqueue`.

A job may run more than once, so it must be safe to repeat. `python -m app.worker` runs them.
See docs/jobs.md.
"""

import json
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

import httpx
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.alerts import Alerts
from app.config import Settings
from app.live import Live
from app.metrics import Metrics
from app.models import JobOutbox


@dataclass(frozen=True)
class Services:
    """What a job can use."""

    sessions: async_sessionmaker[AsyncSession]
    http: httpx.AsyncClient
    settings: Settings
    alerts: Alerts | None = None
    metrics: Metrics | None = None
    # Tells the open pages of a change a job made. Off until REALTIME_PROVIDER is set.
    live: Live = Live()


Job = Callable[[Services, dict[str, object]], Awaitable[None]]
JOBS: dict[str, Job] = {}
# In bytes. A full batch of the worker's then fits every queue platform, and one refused
# message cannot stop all the others in the outbox.
MAX_BODY = 10 * 1024


def job(name: str) -> Callable[[Job], Job]:
    def register(function: Job) -> Job:
        if name in JOBS:
            raise ValueError(f"A job is already called {name!r}.")
        JOBS[name] = function
        return function

    return register


def message(name: str, data: dict[str, object]) -> str:
    return json.dumps({"job": name, "data": data})


def enqueue(session: AsyncSession, name: str, data: dict[str, object]) -> None:
    """Queue a job when the session's transaction commits, and only then.

    Keep `data` small, such as ids: the whole job is 10 KB at most.
    """
    if name not in JOBS:
        raise ValueError(f"There is no job called {name!r}.")
    body = message(name, data)
    if len(body.encode()) > MAX_BODY:
        raise ValueError("A job and its data are 10 KB at most. Pass ids, not contents.")
    session.add(JobOutbox(body=body))
