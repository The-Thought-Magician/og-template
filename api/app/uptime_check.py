"""Our own checker: a job that gets every watched address and alerts for one that fails."""

import asyncio

import httpx
from sqlalchemy import select, update

from app.jobs import Services, job
from app.models import UptimeCheck
from app.platforms.alerts import Alert

CHECK = "check-addresses"
# Seconds for one address, and how many are looked at at once.
TIMEOUT = 10.0
AT_ONCE = 5


async def answers(http: httpx.AsyncClient, url: str) -> bool:
    """Whether the address answers without an error. A redirect counts and is not followed."""
    try:
        # Streamed, so that a large page is not read.
        async with http.stream("GET", url, timeout=TIMEOUT) as response:
            return response.status_code < 400
    except httpx.HTTPError:
        return False


@job(CHECK)
async def check_addresses(services: Services, data: dict[str, object]) -> None:
    async with services.sessions() as session:
        watched = list(await session.scalars(select(UptimeCheck).order_by(UptimeCheck.id)))
    limit = asyncio.Semaphore(AT_ONCE)

    async def look(url: str) -> bool:
        async with limit:
            return await answers(services.http, url)

    found = await asyncio.gather(*(look(check.url) for check in watched))
    async with services.sessions.begin() as session:
        for check, up in zip(watched, found, strict=True):
            statement = update(UptimeCheck).where(UptimeCheck.id == check.id).values(up=up)
            await session.execute(statement)
    for check, up in zip(watched, found, strict=True):
        if services.alerts and not up:
            # The name is the owner's own. The address could hold a key, so it is left out.
            services.alerts.report(
                Alert(
                    key=f"uptime:{check.id}",
                    title="An address check is failing",
                    text=f"The check {check.name} did not get an answer it accepts.",
                )
            )
