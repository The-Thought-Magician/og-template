"""Runs automations as jobs, and sets off the timed ones. See docs/contract.md "Automations".

A run that is queued runs once. A run left "running" for 15 minutes is tried again, so a crash
does not stop it for good. Each step has its own transaction; a step that fails is the last one.
"""

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID
from zoneinfo import ZoneInfo

from pydantic import TypeAdapter
from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.automations.hooks import ROOT, RUN_JOB, matched_rows, queue
from app.automations.shapes import Step
from app.automations.steps import plan, run_step
from app.automations.values import Ctx, StepFailed
from app.jobs import Services, job
from app.models import Automation, AutomationDay, AutomationRun, Notice, TableRow

TICK = "automation-tick"
FAILURES_OFF = 10
STUCK_AFTER = timedelta(minutes=15)
KEEP = timedelta(days=30)
OFF = "The automation is off."
NOT_MATCHING = "The row does not match the conditions, so nothing was done."
SCHEDULED = ("every", "date_arrives")
TURNED_OFF = 'The automation "{title}" was turned off after {count} failed runs in a row.'
STEP_FAILED = "Step {number} did not work: {sentence}"
steps_of = TypeAdapter(list[Step])


@dataclass(frozen=True)
class Outcome:
    state: str
    sentences: tuple[str, ...]


def due(run: AutomationRun) -> bool:
    if run.state == "queued":
        return True
    return (
        run.state == "running"
        and run.started_at is not None
        and datetime.now(UTC) - run.started_at >= STUCK_AFTER
    )


def table_of(trigger: dict[str, Any]) -> UUID | None:
    value = trigger.get("table_id")
    return None if value is None else UUID(str(value))


async def conditions_hold(
    session: AsyncSession, ctx: Ctx, conditions: dict[str, Any] | None
) -> bool:
    if conditions is None:
        return True
    assert ctx.table_id is not None and ctx.target is not None
    found = await matched_rows(session, ctx.team_id, ctx.table_id, conditions, [ctx.target])
    return ctx.target in found


@job(RUN_JOB)
async def run_one(services: Services, data: dict[str, object]) -> None:
    await perform(services, UUID(str(data["run"])))


async def start(session: AsyncSession, run_id: UUID) -> tuple[Ctx, list[Step]] | None:
    """Locks the run and says it is running, or returns None when there is nothing to do."""
    found = (
        await session.execute(
            select(AutomationRun, Automation)
            .join(Automation, Automation.id == AutomationRun.automation_id)
            .where(AutomationRun.id == run_id)
            .with_for_update(of=AutomationRun)
        )
    ).one_or_none()
    if found is None:
        return None
    run, automation = found.tuple()
    if not due(run):
        return None
    if not automation.turned_on:
        run.state, run.what = "skipped", OFF
        return None
    ctx = Ctx(
        automation_id=automation.id,
        team_id=automation.team_id,
        title=automation.title,
        made_by=automation.made_by,
        table_id=table_of(automation.trigger),
        target=run.target_id,
        depth=run.depth,
        secret=automation.secret,
        test=automation.test,
    )
    steps = list(steps_of.validate_python(automation.steps))
    if not await conditions_hold(session, ctx, automation.conditions):
        run.state, run.what = "skipped", NOT_MATCHING
        return None
    run.state, run.started_at = "running", datetime.now(UTC)
    return ctx, steps


async def execute(services: Services, ctx: Ctx, steps: list[Step]) -> Outcome:
    if ctx.test:
        return Outcome("tested", tuple(plan(step) for step in steps))
    done: list[str] = []
    for number, step in enumerate(steps, 1):
        try:
            done.append(await run_step(services, ctx, step))
        except StepFailed as error:
            sentence = STEP_FAILED.format(number=number, sentence=error)
            return Outcome("failed", (*done, sentence))
    return Outcome("done", tuple(done))


async def settle(
    session: AsyncSession, run_id: UUID, automation_id: UUID, outcome: Outcome
) -> None:
    """Writes what happened, counts the failures in a row and turns an automation off at 10."""
    what = " ".join(outcome.sentences)[:1000]
    await session.execute(
        update(AutomationRun)
        .where(AutomationRun.id == run_id)
        .values(state=outcome.state, what=what)
    )
    if outcome.state == "done":
        await session.execute(
            update(Automation).where(Automation.id == automation_id).values(failures=0)
        )
    if outcome.state != "failed":
        return
    automation = await session.get(Automation, automation_id)
    if automation is None:
        return
    automation.failures += 1
    if automation.failures < FAILURES_OFF:
        return
    automation.turned_on = False
    automation.failures = 0
    if automation.made_by is not None:
        session.add(
            Notice(
                user_id=automation.made_by,
                team_id=automation.team_id,
                text=TURNED_OFF.format(title=automation.title, count=FAILURES_OFF),
            )
        )


async def perform(services: Services, run_id: UUID) -> None:
    async with services.sessions.begin() as session:
        started = await start(session, run_id)
        if started is None:
            return
    ctx, steps = started
    outcome = await execute(services, ctx, steps)
    async with services.sessions.begin() as session:
        await settle(session, run_id, ctx.automation_id, outcome)


async def fire_timed(
    session: AsyncSession, services: Services, automation: Automation, now: datetime
) -> None:
    """Queues the runs a timed automation has due now. A run's key stops a second queueing."""
    trigger = automation.trigger
    local = now.astimezone(ZoneInfo(trigger["zone"]))
    if trigger["kind"] == "every":
        weekday = trigger.get("weekday")
        if weekday is not None and local.weekday() != weekday:
            return
        if local.strftime("%H:%M") < trigger["time"]:
            return
        event = f"every:{local.date().isoformat()}"
        await queue(
            session, services.settings, automation.team_id, [automation], [None], event, ROOT
        )
        return
    today = local.date().isoformat()
    rows = list(
        await session.scalars(
            select(TableRow.id).where(
                TableRow.table_id == UUID(str(trigger["table_id"])),
                TableRow.cells[str(trigger["column"])].astext == today,
            )
        )
    )
    await queue(
        session, services.settings, automation.team_id, [automation], rows, f"date:{today}", ROOT
    )


@job(TICK)
async def tick(services: Services, data: dict[str, object]) -> None:
    now = datetime.now(UTC)
    async with services.sessions.begin() as session:
        await session.execute(delete(AutomationRun).where(AutomationRun.created_at < now - KEEP))
        await session.execute(delete(AutomationDay).where(AutomationDay.day < (now - KEEP).date()))
        if not services.settings.automations_enabled:
            return
        scheduled = list(
            await session.scalars(
                select(Automation).where(
                    Automation.turned_on.is_(True),
                    Automation.trigger["kind"].astext.in_(SCHEDULED),
                )
            )
        )
        for automation in scheduled:
            await fire_timed(session, services, automation, now)
