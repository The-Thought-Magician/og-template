"""Sets off automations when rows or cards change. Called inside the change's own transaction.

A run is a row in automation_runs with a unique key, and its job is queued in that same
transaction. So a change and the runs it sets off are saved together, or not at all, and a
repeated job finds its run done and does nothing.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings
from app.jobs import enqueue
from app.models import Automation, AutomationDay, AutomationRun, TableRow
from app.tables.query import rows_matching
from app.teams import is_pro

RUN_JOB = "automation-run"
CHAIN_LIMIT = 5
CHAIN_STOPPED = "The chain stopped after 5 automations, so this one did not run."
RUNS_USED_UP = "The team's automation runs for today are used up."


@dataclass(frozen=True)
class Chain:
    """The run that made this change, if one did. Its own automation is not set off again."""

    origin: UUID | None = None
    depth: int = 0


ROOT = Chain()


def today() -> date:
    return datetime.now(UTC).date()


async def take_day(session: AsyncSession, team_id: UUID, field: str, limit: int) -> bool:
    """Counts one more of the team's `field` today, unless today's limit is used up."""
    await session.execute(
        insert(AutomationDay)
        .values(team_id=team_id, day=today())
        .on_conflict_do_nothing(index_elements=[AutomationDay.team_id, AutomationDay.day])
    )
    day = await session.scalar(
        select(AutomationDay)
        .where(AutomationDay.team_id == team_id, AutomationDay.day == today())
        .with_for_update()
    )
    assert day is not None
    used = getattr(day, field)
    if used >= limit:
        return False
    setattr(day, field, used + 1)
    return True


async def email_limit(session: AsyncSession, settings: Settings, team_id: UUID) -> int:
    if await is_pro(session, team_id):
        return settings.pro_team_automation_emails
    return settings.free_team_automation_emails


async def queue(
    session: AsyncSession,
    settings: Settings,
    team_id: UUID,
    automations: list[Automation],
    targets: Sequence[UUID | None],
    event: str,
    chain: Chain,
) -> None:
    """One run for each automation and target, each with its own key. `event` tells the changes
    apart, so one row set off by two changes gets two runs."""
    for automation in automations:
        if automation.id == chain.origin:
            continue
        for target in targets:
            key = f"{automation.id}:{target}:{event}"
            run_id = await session.scalar(
                insert(AutomationRun)
                .values(
                    id=uuid4(),
                    automation_id=automation.id,
                    key=key,
                    state="queued",
                    depth=chain.depth + 1,
                    target_id=target,
                    what="",
                )
                .on_conflict_do_nothing(index_elements=[AutomationRun.key])
                .returning(AutomationRun.id)
            )
            if run_id is None:
                continue
            if chain.depth + 1 > CHAIN_LIMIT:
                await _skip(session, run_id, CHAIN_STOPPED)
            elif not await take_day(session, team_id, "runs", settings.automation_runs_a_day):
                await _skip(session, run_id, RUNS_USED_UP)
            else:
                enqueue(session, RUN_JOB, {"run": str(run_id)})


async def _skip(session: AsyncSession, run_id: UUID, sentence: str) -> None:
    await session.execute(
        update(AutomationRun)
        .where(AutomationRun.id == run_id)
        .values(state="skipped", what=sentence)
    )


async def on_table(
    session: AsyncSession, team_id: UUID, table_id: UUID | None, kinds: tuple[str, ...]
) -> list[Automation]:
    """The automations that are on, of these trigger kinds, on this table of the team."""
    kind = Automation.trigger["kind"].astext
    statement = select(Automation).where(
        Automation.team_id == team_id,
        Automation.turned_on.is_(True),
        kind.in_(kinds),
    )
    if table_id is not None:
        statement = statement.where(Automation.trigger["table_id"].astext == str(table_id))
    return list(await session.scalars(statement.order_by(Automation.created_at, Automation.id)))


async def matched_rows(
    session: AsyncSession,
    team_id: UUID,
    table_id: UUID,
    filter: dict[str, Any],
    row_ids: list[UUID],
) -> set[UUID]:
    """Which of these rows the filter keeps now. A filter is in the query's shape."""
    clause = await rows_matching(session, team_id, table_id, filter)
    found = await session.scalars(select(TableRow.id).where(TableRow.id.in_(row_ids), clause))
    return set(found)


async def matches_before(
    session: AsyncSession,
    settings: Settings,
    team_id: UUID,
    table_id: UUID,
    row_ids: list[UUID],
) -> dict[UUID, set[UUID]]:
    """For each "comes to match" automation of the table: the rows that match before a change."""
    if not settings.automations_enabled:
        return {}
    found: dict[UUID, set[UUID]] = {}
    for automation in await on_table(session, team_id, table_id, ("row_matches",)):
        found[automation.id] = await matched_rows(
            session, team_id, table_id, automation.trigger["filter"], row_ids
        )
    return found


async def rows_made(
    session: AsyncSession,
    settings: Settings,
    team_id: UUID,
    table_id: UUID,
    row_ids: list[UUID],
    chain: Chain,
) -> None:
    if not settings.automations_enabled or not row_ids:
        return
    found = await on_table(session, team_id, table_id, ("row_made",))
    for automation in found:
        await queue(session, settings, team_id, [automation], row_ids, "made", chain)


async def rows_changed(
    session: AsyncSession,
    settings: Settings,
    team_id: UUID,
    table_id: UUID,
    row_ids: list[UUID],
    column_ids: set[str],
    before: dict[UUID, set[UUID]],
    chain: Chain,
) -> None:
    """Sets off the automations whose chosen columns were given, and those whose filter the rows
    now match and did not match before the change."""
    if not settings.automations_enabled or not row_ids:
        return
    event = uuid4().hex
    for automation in await on_table(session, team_id, table_id, ("row_changed",)):
        if column_ids & set(automation.trigger["columns"]):
            await queue(session, settings, team_id, [automation], row_ids, event, chain)
    for automation in await on_table(session, team_id, table_id, ("row_matches",)):
        now = await matched_rows(session, team_id, table_id, automation.trigger["filter"], row_ids)
        came = now - before.get(automation.id, set())
        await queue(session, settings, team_id, [automation], sorted(came, key=str), event, chain)


async def form_answered(
    session: AsyncSession,
    settings: Settings,
    team_id: UUID,
    table_id: UUID,
    form_id: UUID,
    row_id: UUID,
) -> None:
    if not settings.automations_enabled:
        return
    kind = Automation.trigger["kind"].astext
    statement = select(Automation).where(
        Automation.team_id == team_id,
        Automation.turned_on.is_(True),
        kind == "form_answer",
        Automation.trigger["form_id"].astext == str(form_id),
    )
    for automation in await session.scalars(statement):
        await queue(session, settings, team_id, [automation], [row_id], "answer", ROOT)


async def card_event(
    session: AsyncSession,
    settings: Settings,
    team_id: UUID,
    board_id: UUID,
    card_id: UUID,
    kind: str,
    list_id: UUID,
    chain: Chain,
) -> None:
    """A card made (kind "card_made") or moved to a list (kind "card_moved") on this board."""
    if not settings.automations_enabled:
        return
    found = [
        automation
        for automation in await on_board(session, board_id, kind)
        if automation.trigger.get("list_id") in (None, str(list_id))
    ]
    event = "made" if kind == "card_made" else uuid4().hex
    await queue(session, settings, team_id, found, [card_id], event, chain)


async def on_board(session: AsyncSession, board_id: UUID, kind: str) -> list[Automation]:
    statement = select(Automation).where(
        Automation.board_id == board_id,
        Automation.turned_on.is_(True),
        Automation.trigger["kind"].astext == kind,
    )
    return list(await session.scalars(statement.order_by(Automation.created_at, Automation.id)))
