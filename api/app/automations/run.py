"""Runs automations as jobs, and sets off the timed ones. See docs/contract.md "Automations".

A run that is queued runs once. A run left "running" for 15 minutes is tried again, so a crash
does not stop it for good. Each step that writes saves its progress in its own transaction, so
a step is never done twice. An email or web step is marked before it is sent: if the job stops
after that, the run says the step may not have been sent, and does not send it again.
"""

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID
from zoneinfo import ZoneInfo

from pydantic import TypeAdapter
from sqlalchemy import and_, delete, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.automations.hooks import ROOT, RUN_JOB, matched_rows, queue
from app.automations.shapes import Email, Step, Web
from app.automations.steps import Done, plan, run_step, sending
from app.automations.values import Ctx, StepFailed
from app.jobs import Services, enqueue, job
from app.live_changes import announce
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
MAY_NOT_BE_SENT = "Step {number} may not have been sent."
UNEXPECTED = "A step stopped with an error, so the run ended."
steps_of = TypeAdapter(list[Step])


class Superseded(Exception):
    """Another job went on with this run, so this one stops without writing anything."""


@dataclass(frozen=True)
class Outcome:
    state: str
    sentences: tuple[str, ...]


@dataclass(frozen=True)
class Started:
    """What a run needs to go on: its context, its steps, how many are done and what they said."""

    ctx: Ctx
    steps: list[Step]
    done: int
    sentences: list[str]


def joined(sentences: list[str]) -> str:
    return " ".join(sentences)[:1000]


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


async def start(session: AsyncSession, run_id: UUID) -> Started | None:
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
    if run.steps_done == 0 and not await conditions_hold(session, ctx, automation.conditions):
        run.state, run.what = "skipped", NOT_MATCHING
        return None
    run.state, run.started_at = "running", datetime.now(UTC)
    return Started(ctx, steps, run.steps_done, [run.what] if run.what else [])


async def claim(session: AsyncSession, run_id: UUID, number: int) -> None:
    """Locks the run and checks the step before `number` is the last one done. A job that was
    queued again while this one still runs finds a step done it did not do, and stops here."""
    done = await session.scalar(
        select(AutomationRun.steps_done).where(AutomationRun.id == run_id).with_for_update()
    )
    if done != number - 1:
        raise Superseded


async def progress(session: AsyncSession, run_id: UUID, number: int, sentences: list[str]) -> None:
    """Saves the step as done. Its time is kept fresh, so a run still going is not queued again."""
    await session.execute(
        update(AutomationRun)
        .where(AutomationRun.id == run_id)
        .values(steps_done=number, what=joined(sentences), started_at=datetime.now(UTC))
    )


async def tell_pages(services: Services, team_id: UUID, done: Done) -> None:
    """Tells the open pages of the book or board a step changed, after its change is saved."""
    if done.tell is None or services.live.platform is None:
        return
    kind, id = done.tell
    await announce(services.live, services.sessions, team_id, kind, (id,))


async def do_step(
    services: Services, run_id: UUID, ctx: Ctx, step: Step, number: int, sentences: list[str]
) -> Done:
    """Does one step and saves its progress. A step that writes does both in one transaction; a
    step that sends is marked first, so a crash after the send does not send it again."""
    if isinstance(step, Email | Web):
        async with services.sessions.begin() as session:
            await claim(session, run_id, number)
            marked = MAY_NOT_BE_SENT.format(number=number)
            await progress(session, run_id, number, [*sentences, marked])
        sentence = await sending(services, ctx, step)
        async with services.sessions.begin() as session:
            await progress(session, run_id, number, [*sentences, sentence])
        return Done(sentence)
    async with services.sessions.begin() as session:
        await claim(session, run_id, number)
        done = await run_step(session, services, ctx, step)
        await progress(session, run_id, number, [*sentences, done.sentence])
    await tell_pages(services, ctx.team_id, done)
    return done


async def execute(services: Services, run_id: UUID, started: Started) -> Outcome | None:
    if started.ctx.test:
        return Outcome("tested", tuple(plan(step) for step in started.steps))
    sentences = started.sentences
    for number, step in enumerate(started.steps, 1):
        if number <= started.done:
            continue
        try:
            done = await do_step(services, run_id, started.ctx, step, number, sentences)
        except Superseded:
            return None
        except StepFailed as error:
            failed = STEP_FAILED.format(number=number, sentence=error)
            return Outcome("failed", (*sentences, failed))
        except Exception:  # The error's text may hold data, so only the fact is kept.
            return Outcome("failed", (*sentences, UNEXPECTED))
        sentences.append(done.sentence)
    return Outcome("done", tuple(sentences))


async def settle(
    session: AsyncSession, run_id: UUID, automation_id: UUID, outcome: Outcome
) -> None:
    """Writes what happened, counts the failures in a row and turns an automation off at 10."""
    what = joined(list(outcome.sentences))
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
    outcome = await execute(services, run_id, started)
    if outcome is None:
        return
    async with services.sessions.begin() as session:
        await settle(session, run_id, started.ctx.automation_id, outcome)


async def fire_timed(
    session: AsyncSession, services: Services, automation: Automation, now: datetime
) -> None:
    """Queues the runs a timed automation has due now. A run's key stops a second queueing.

    One turned on after its time today waits for the next time; a date one turned on today
    waits for tomorrow.
    """
    trigger = automation.trigger
    zone = ZoneInfo(trigger["zone"])
    local = now.astimezone(zone)
    turned_on = automation.turned_on_at
    if trigger["kind"] == "every":
        weekday = trigger.get("weekday")
        if weekday is not None and local.weekday() != weekday:
            return
        if local.strftime("%H:%M") < trigger["time"]:
            return
        if turned_on is not None and turned_on > at_time(local, trigger["time"]):
            return
        event = f"every:{local.date().isoformat()}"
        await queue(
            session, services.settings, automation.team_id, [automation], [None], event, ROOT
        )
        return
    if turned_on is not None and turned_on.astimezone(zone).date() >= local.date():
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


def at_time(local: datetime, hhmm: str) -> datetime:
    hour, minute = (int(part) for part in hhmm.split(":"))
    return local.replace(hour=hour, minute=minute, second=0, microsecond=0)


@job(TICK)
async def tick(services: Services, data: dict[str, object]) -> None:
    now = datetime.now(UTC)
    async with services.sessions.begin() as session:
        await session.execute(delete(AutomationRun).where(AutomationRun.created_at < now - KEEP))
        await session.execute(delete(AutomationDay).where(AutomationDay.day < (now - KEEP).date()))
        await session.execute(delete(Notice).where(Notice.created_at < now - KEEP))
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
        stuck = await session.scalars(
            select(AutomationRun.id).where(
                or_(
                    and_(
                        AutomationRun.state == "queued",
                        AutomationRun.created_at < now - STUCK_AFTER,
                    ),
                    and_(
                        AutomationRun.state == "running",
                        AutomationRun.started_at < now - STUCK_AFTER,
                    ),
                )
            )
        )
        for run_id in stuck:
            enqueue(session, RUN_JOB, {"run": str(run_id)})
