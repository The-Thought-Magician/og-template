import json
import logging
from collections.abc import AsyncIterator
from contextlib import aclosing
from datetime import UTC, datetime
from typing import Annotated, Any, Literal
from uuid import UUID

from anthropic.types.beta import BetaMessageParam
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import StreamingResponse
from pydantic import AfterValidator, BaseModel, StringConstraints, ValidationError
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import CurrentUser
from app.config import AppSettings
from app.db import Session
from app.insights.ai import AIError, AIStopped, answer, explain
from app.insights.source import Field, Report, Snapshot, SourceError
from app.insights.sources import SOURCES
from app.models import Insight, Message
from app.usage import give_back, take

router = APIRouter(prefix="/api/insights")
logger = logging.getLogger(__name__)


class SourceInfo(BaseModel):
    id: str
    name: str
    description: str
    fields: list[Field]
    suggestions: list[str]
    notice: str | None


@router.get("/sources")
async def list_sources(user: CurrentUser) -> list[SourceInfo]:
    return [SourceInfo.model_validate(source, from_attributes=True) for source in SOURCES.values()]


# The database returns times in the zone of its connection.
UtcTime = Annotated[datetime, AfterValidator(lambda time: time.astimezone(UTC))]


class NewInsight(BaseModel):
    source: str
    params: dict[str, Any]


class MessageOut(BaseModel):
    id: UUID
    role: Literal["user", "assistant"]
    content: str
    created_at: UtcTime

    def as_turn(self) -> BetaMessageParam:
        if self.role == "user":
            return {"role": "user", "content": self.content}
        return {"role": "assistant", "content": self.content}


class Pair(BaseModel):
    messages: list[MessageOut]


class InsightSummary(BaseModel):
    id: UUID
    source: str
    title: str
    created_at: UtcTime


class InsightOut(InsightSummary):
    snapshot: Snapshot
    report: Report
    suggestions: list[str]
    notice: str | None
    messages: list[MessageOut]


async def history(session: AsyncSession, insight_id: UUID) -> list[MessageOut]:
    rows = await session.scalars(
        select(Message).where(Message.insight_id == insight_id).order_by(Message.position)
    )
    return [MessageOut.model_validate(row, from_attributes=True) for row in rows]


def full(row: Insight, messages: list[MessageOut]) -> InsightOut:
    snapshot = Snapshot.model_validate(row.snapshot)
    # The source may have been removed since this insight was saved.
    source = SOURCES.get(row.source)
    return InsightOut(
        id=row.id,
        source=row.source,
        title=snapshot.title,
        created_at=row.created_at,
        snapshot=snapshot,
        report=Report.model_validate(row.report),
        suggestions=source.suggestions if source else [],
        notice=source.notice if source else None,
        messages=messages,
    )


@router.get("")
async def list_insights(user: CurrentUser, session: Session) -> list[InsightSummary]:
    title = func.jsonb_extract_path_text(Insight.snapshot, "title").label("title")
    rows = await session.execute(
        select(Insight.id, Insight.source, title, Insight.created_at)
        .where(Insight.user_id == user.id)
        .order_by(Insight.created_at.desc())
        .limit(50)
    )
    return [InsightSummary.model_validate(row, from_attributes=True) for row in rows]


@router.post("", status_code=201)
async def create_insight(
    body: NewInsight,
    request: Request,
    user: CurrentUser,
    session: Session,
    settings: AppSettings,
) -> InsightOut:
    source = SOURCES.get(body.source)
    if source is None:
        raise HTTPException(404, "No source with that name was found.")
    try:
        params = source.params.model_validate(body.params)
    except ValidationError as error:
        # The app turns this into the same sentence as for any other invalid input.
        raise RequestValidationError(
            [{**item, "loc": ("body", "params", *item["loc"])} for item in error.errors()]
        ) from error
    ai = request.app.state.ai
    if ai is None:
        raise HTTPException(503, "AI is not set up yet.")
    await take(session, user, settings)
    try:
        snapshot = await source.fetch(request.app.state.http, params)
        report = await explain(ai, settings.ai_model, source, snapshot)
        row = Insight(
            user_id=user.id,
            source=source.id,
            snapshot=snapshot.model_dump(mode="json"),
            report=report.model_dump(mode="json"),
        )
        session.add(row)
        await session.commit()
    except Exception as error:
        await session.rollback()
        if not isinstance(error, AIStopped):
            await give_back(session, user)
        if isinstance(error, SourceError | AIError):
            raise HTTPException(502, str(error)) from error
        raise
    return full(row, [])


async def owned_insight(insight_id: str, user: CurrentUser, session: Session) -> Insight:
    try:
        wanted = UUID(insight_id)
    except ValueError:
        row = None
    else:
        row = await session.scalar(
            select(Insight).where(Insight.id == wanted, Insight.user_id == user.id)
        )
    if row is None:
        raise HTTPException(404, "No insight with that id was found.")
    return row


Owned = Annotated[Insight, Depends(owned_insight)]


@router.get("/{insight_id}")
async def open_insight(row: Owned, session: Session) -> InsightOut:
    return full(row, await history(session, row.id))


def event(name: str, data: str) -> str:
    return f"event: {name}\ndata: {data}\n\n"


async def save(session: AsyncSession, insight_id: UUID, question: str, reply: str) -> Pair:
    # Positions are handed out at insert time, so one writer at a time per insight keeps
    # each question next to its answer.
    await session.execute(select(Insight.id).where(Insight.id == insight_id).with_for_update())
    asked = Message(insight_id=insight_id, role="user", content=question)
    session.add(asked)
    await session.flush()
    answered = Message(insight_id=insight_id, role="assistant", content=reply)
    session.add(answered)
    await session.commit()
    return Pair(
        messages=[MessageOut.model_validate(m, from_attributes=True) for m in (asked, answered)]
    )


def storable(text: str) -> str:
    # Refused here because the save would fail after the answer, which gives the unit back.
    if "\x00" in text:
        raise ValueError("it must not hold a null character")
    return text


class Question(BaseModel):
    content: Annotated[
        str,
        StringConstraints(strip_whitespace=True, min_length=1, max_length=2000),
        AfterValidator(storable),
    ]


@router.post("/{insight_id}/messages")
async def ask(
    body: Question,
    row: Owned,
    request: Request,
    user: CurrentUser,
    session: Session,
    settings: AppSettings,
) -> StreamingResponse:
    source = SOURCES.get(row.source)
    if source is None:
        raise HTTPException(
            409,
            "The source of this insight is no longer available, so it cannot answer questions.",
        )
    ai = request.app.state.ai
    if ai is None:
        raise HTTPException(503, "AI is not set up yet.")
    sessions = request.app.state.sessions
    insight_id = row.id
    snapshot = Snapshot.model_validate(row.snapshot)
    report = Report.model_validate(row.report)
    # Read everything before take(): a later query would hold a connection for the whole stream.
    earlier: list[BetaMessageParam] = []
    for message in await history(session, insight_id):
        earlier.append(message.as_turn())
    await take(session, user, settings)

    async def events() -> AsyncIterator[str]:
        pieces: list[str] = []
        outcome: Pair | str
        try:
            async with aclosing(
                answer(ai, settings.ai_model, source, snapshot, report, earlier, body.content)
            ) as reply:
                async for piece in reply:
                    pieces.append(piece)
                    yield event("text", json.dumps({"text": piece}))
            async with sessions() as own:
                outcome = await save(own, insight_id, body.content, "".join(pieces))
        except AIStopped as error:
            yield event("error", json.dumps({"detail": str(error)}))
            return
        except AIError as error:
            outcome = str(error)
        except Exception:
            logger.exception("Could not answer a question on insight %s", insight_id)
            outcome = "Something went wrong. Try again."
        if isinstance(outcome, Pair):
            yield event("done", outcome.model_dump_json())
        else:
            # A refund that fails too must not leave the stream without its last event.
            try:
                async with sessions() as own:
                    await give_back(own, user)
            except Exception:
                logger.exception("Could not give the unit back for insight %s", insight_id)
            yield event("error", json.dumps({"detail": outcome}))

    return StreamingResponse(
        events(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache, no-transform", "X-Accel-Buffering": "no"},
    )
