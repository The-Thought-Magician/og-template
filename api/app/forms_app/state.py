"""Whether a form app takes answers now: its opening and closing times, and its answers in all.

The answers in all are counted a day at a time, in form_counts, with no visitor kept.
"""

import hashlib
import hmac
from datetime import UTC, datetime
from typing import Any, Literal
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings
from app.forms_app.design import moment
from app.models import FormCount
from app.usage import today

ANSWER = "answer"
CONFIRM = "confirm"


def closed_reason(
    design: dict[str, Any], total: int, now: datetime
) -> Literal["time", "number"] | None:
    """Why a form takes no answers now: by time or by number, or None when it takes them. A form
    closed by hand is not in the design, so that reason is the caller's."""
    opens = moment(design["opens_at"])
    closes = moment(design["closes_at"])
    most = design["most_answers"]
    if (opens is not None and now < opens) or (closes is not None and now >= closes):
        return "time"
    if most is not None and total >= most:
        return "number"
    return None


def closed_word(design: dict[str, Any], total: int, now: datetime) -> str | None:
    """The word a visitor reads when the form takes no answers now, or None when it takes them."""
    return None if closed_reason(design, total, now) is None else str(design["closed_text"])


async def answers_total(session: AsyncSession, form_id: UUID) -> int:
    held = await session.scalar(
        select(func.coalesce(func.sum(FormCount.count), 0)).where(
            FormCount.form_id == form_id, FormCount.event == ANSWER
        )
    )
    return int(held or 0)


async def count_up(session: AsyncSession, form_id: UUID, event: str, question: str = "") -> None:
    """Adds one to today's count of an event of a form."""
    await session.execute(
        insert(FormCount)
        .values(form_id=form_id, day=today(), event=event, question=question, count=1)
        .on_conflict_do_update(
            index_elements=[FormCount.form_id, FormCount.day, FormCount.event, FormCount.question],
            set_={"count": FormCount.count + 1},
        )
    )


async def confirms_today(session: AsyncSession, form_id: UUID) -> int:
    held = await session.scalar(
        select(FormCount.count).where(
            FormCount.form_id == form_id,
            FormCount.day == today(),
            FormCount.event == CONFIRM,
            FormCount.question == "",
        )
    )
    return held or 0


def email_key(settings: Settings, address: str) -> str:
    """A keyed hash of the address, with no day in it: one email answers a form once, ever."""
    key = settings.form_key.get_secret_value().encode()
    text = f"answer|{address.lower()}"
    return hmac.new(key, text.encode(), hashlib.sha256).hexdigest()


def address_key(settings: Settings, purpose: str, address: str) -> str:
    """A keyed hash of a visitor's address for one purpose, so that no address is kept, not even in
    memory."""
    key = settings.form_key.get_secret_value().encode()
    return hmac.new(key, f"{purpose}|{address}".encode(), hashlib.sha256).hexdigest()


def now() -> datetime:
    return datetime.now(UTC)
