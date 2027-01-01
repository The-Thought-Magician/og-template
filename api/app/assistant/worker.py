"""Work outside web requests: Telegram, reminders and scheduled prompts.

One copy runs, held by a Postgres lock. A reminder is turned into a message in the same
transaction that moves it on, so a restart neither loses nor repeats it. A message is marked
before it is sent, so it is never sent twice.
"""

import asyncio
import hashlib
import logging
import secrets
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from uuid import UUID

import httpx
from anthropic import AsyncAnthropic
from sqlalchemy import and_, delete, func, or_, select, update
from sqlalchemy.ext.asyncio import (
    AsyncConnection,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from app import live
from app.assistant import budget, reactions, voice
from app.assistant.access import find_owner
from app.assistant.browser.driver import driver_for
from app.assistant.channel import Channel, Event, Pressed, Said, Voice
from app.assistant.gate import Gate, Refused
from app.assistant.google_api import Google
from app.assistant.loop import Assistant, Halted, Unavailable
from app.assistant.telegram import Telegram
from app.assistant.text import visible
from app.assistant.toolbox import toolbox
from app.assistant.when import local, next_after
from app.config import Settings
from app.models import (
    AssistantAction,
    AssistantConversation,
    AssistantNotice,
    AssistantReminder,
    AssistantState,
)
from app.platforms import PlatformError, connect
from app.platforms.email import Sender
from app.platforms.transcribe import MAX_BYTES, Audio, Transcriber, Unusable, too_long

log = logging.getLogger("app.assistant")
EVERY = 5.0
LATE = timedelta(minutes=5)
AFTER_LIMIT = timedelta(minutes=10)
CODE_LASTS = timedelta(minutes=10)
# Any fixed number that nothing else locks.
ONE_COPY = 7_420_001
USED_UP = "Today's AI limit is used up. Scheduled work waits. Reminders still arrive."
FORWARDED = "I do not read forwarded messages. Write what you want yourself."
STOPPED = "The assistant is stopped. Turn it on in the web app."
# The message certainly did not arrive, so it can be sent again.
NOT_SENT = {"ConnectError", "ConnectTimeout"}


def email_sender(settings: Settings, http: httpx.AsyncClient) -> Sender | None:
    name = settings.email_provider or (
        None if settings.web_origin.startswith("https://") else "outbox"
    )
    return connect("email", name, http, Sender) if name else None


def _digest(code: str) -> str:
    return hashlib.sha256(code.encode()).hexdigest()


async def new_link_code(gate: Gate, owner: UUID, now: datetime) -> str:
    code = secrets.token_urlsafe(12)
    async with gate.sessions.begin() as session:
        state = await gate.state(session, owner)
        state.link_hash = _digest(code)
        state.link_expires_at = now + CODE_LASTS
    return code


DECIDED = {
    "done": "Done.",
    "refused": "Refused. Nothing was done.",
    "failed": "It failed. See Activity in the web app for why.",
    "unknown": "It is not known whether this happened. Check before trying again.",
}


class Worker:
    def __init__(
        self, assistant: Assistant, channel: Channel | None, transcriber: Transcriber | None = None
    ) -> None:
        self.transcriber = transcriber
        self.assistant = assistant
        self.channel = channel
        self.gate = assistant.gate
        self.sessions = assistant.sessions
        self.settings = assistant.settings
        # The words or the voice note, the message to react to, and whether "seen" was put on it.
        self.asked: asyncio.Queue[tuple[str | Voice, tuple[int, int] | None, bool]] = (
            asyncio.Queue()
        )
        # One queue, so that a later reaction never arrives before an earlier one.
        self.reacting: asyncio.Queue[tuple[int, int, str]] = asyncio.Queue()
        self.last_reaction: dict[str, str] = {}
        self.not_before = datetime.min.replace(tzinfo=UTC)

    async def owner(self) -> UUID | None:
        async with self.sessions() as session:
            user = await find_owner(session, self.settings)
            return user.id if user else None

    async def _state(self, owner: UUID) -> AssistantState:
        async with self.sessions.begin() as session:
            return await self.gate.state(session, owner)

    async def say(self, owner: UUID, text: str) -> None:
        async with self.sessions.begin() as session:
            session.add(AssistantNotice(user_id=owner, text=text))
        await self.gate.changed(owner)
        await self.deliver(owner)

    async def tick(self, now: datetime) -> None:
        owner = await self.owner()
        if owner is None:
            return
        await self.gate.recover(owner, now)
        await self._remind(owner, now)
        await self.deliver(owner)

    async def _remind(self, owner: UUID, now: datetime) -> None:
        sent = False
        async with self.sessions.begin() as session:
            if (await self.gate.state(session, owner)).stopped:
                return
            due = await session.scalars(
                select(AssistantReminder)
                .where(
                    AssistantReminder.user_id == owner,
                    AssistantReminder.ask_ai.is_(False),
                    AssistantReminder.due_at <= now,
                )
                .order_by(AssistantReminder.due_at)
                .with_for_update(skip_locked=True)
            )
            for reminder in due:
                assert reminder.due_at is not None
                text = f"Reminder: {visible(reminder.text)}"
                if now - reminder.due_at > LATE:
                    text += f"\n(It was due {local(reminder.due_at, self.settings)}.)"
                session.add(AssistantNotice(user_id=owner, text=text))
                sent = True
                reminder.due_at = next_after(
                    reminder.starts_at, reminder.repeat, now, self.settings
                )
        if sent:
            await self.gate.changed(owner)

    async def deliver(self, owner: UUID) -> None:
        state = await self._state(owner)
        if self.channel is None or state.telegram_id is None or state.stopped:
            return
        waiting = select(AssistantAction.id).where(AssistantAction.status == "waiting")
        wanted = or_(
            AssistantNotice.action_id.in_(waiting),
            and_(
                AssistantNotice.action_id.is_(None),
                AssistantNotice.created_at >= state.linked_at,
            ),
        )
        while True:
            async with self.sessions.begin() as session:
                notice = await session.scalar(
                    select(AssistantNotice)
                    .where(
                        AssistantNotice.user_id == owner,
                        AssistantNotice.attempted_at.is_(None),
                        wanted,
                    )
                    .order_by(AssistantNotice.position)
                    .limit(1)
                    .with_for_update(skip_locked=True)
                )
                if notice is None:
                    return
                notice.attempted_at = datetime.now(UTC)
                approval = None
                if notice.action_id:
                    action = await session.get_one(AssistantAction, notice.action_id)
                    approval = action.id if action.status == "waiting" else None
            try:
                await self.channel.send(state.telegram_id, notice.text, approval)
            except PlatformError as error:
                log.warning("message %s not sent: %s %s", notice.id, error.http_status, error.code)
                if error.http_status == 429 or error.code in NOT_SENT:
                    await self._mark(notice.id, attempted_at=None)
                    return
            else:
                await self._mark(notice.id, delivered_at=datetime.now(UTC))

    async def _mark(self, notice_id: UUID, **values: datetime | None) -> None:
        async with self.sessions.begin() as session:
            await session.execute(
                update(AssistantNotice).where(AssistantNotice.id == notice_id).values(**values)
            )

    async def interrupted(self) -> None:
        """Run once at the start: a prompt still marked as running was cut off."""
        owner = await self.owner()
        if owner is None:
            return
        told = False
        async with self.sessions.begin() as session:
            cut = await session.scalars(
                select(AssistantReminder).where(
                    AssistantReminder.user_id == owner,
                    AssistantReminder.running_since.is_not(None),
                )
            )
            for reminder in cut:
                reminder.running_since = None
                session.add(
                    AssistantNotice(
                        user_id=owner,
                        text="A scheduled prompt was interrupted and may not have finished. "
                        f"Check before asking again.\n\n{visible(reminder.text)}",
                    )
                )
                told = True
        if told:
            await self.gate.changed(owner)

    async def _claim(self, session: AsyncSession, owner: UUID, now: datetime) -> (
        tuple[AssistantReminder, datetime] | None
    ):  # fmt: skip
        if (await self.gate.state(session, owner)).stopped:
            return None
        reminder = await session.scalar(
            select(AssistantReminder)
            .where(
                AssistantReminder.user_id == owner,
                AssistantReminder.ask_ai,
                AssistantReminder.due_at <= now,
            )
            .order_by(AssistantReminder.due_at)
            .limit(1)
            .with_for_update(skip_locked=True)
        )
        if reminder is None:
            return None
        due = reminder.due_at
        assert due is not None
        reminder.due_at = next_after(reminder.starts_at, reminder.repeat, now, self.settings)
        reminder.running_since = now
        return reminder, due

    async def scheduled(self, now: datetime) -> None:
        """Run one scheduled prompt that is due."""
        owner = await self.owner()
        if owner is None or now < self.not_before:
            return
        async with self.sessions.begin() as session:
            claimed = await self._claim(session, owner, now)
        if claimed is None:
            return
        reminder, due = claimed
        conversation = await self.assistant.new_conversation(
            owner, scheduled=True, tainted=reminder.tainted
        )
        back: datetime | None = None
        try:
            request = f"Scheduled request from the owner: {reminder.text}"
            answer = await self._turn(owner, conversation, request)
            said = f"{visible(reminder.text)}\n\n{answer}"
        except budget.Spent:
            back = due
            self.not_before = now + AFTER_LIMIT
            said = await self._warn(owner, now)
        except Exception as error:
            log.error("scheduled prompt %s: %s", reminder.id, type(error).__name__)
            reason = str(error) if isinstance(error, Unavailable) else ""
            said = f"A scheduled prompt did not finish. {reason}\n\n{visible(reminder.text)}"
        async with self.sessions.begin() as session:
            values: dict[str, object] = {"running_since": None}
            if back:
                values["due_at"] = back
                await session.execute(
                    delete(AssistantConversation).where(AssistantConversation.id == conversation)
                )
            await session.execute(
                update(AssistantReminder).where(AssistantReminder.id == reminder.id).values(values)
            )
            if said:
                session.add(AssistantNotice(user_id=owner, text=said))
        if said:
            await self.gate.changed(owner)
        await self.deliver(owner)

    async def _warn(self, owner: UUID, now: datetime) -> str:
        """The sentence about the used up limit, once a day."""
        day = budget.today(self.settings, now)
        async with self.sessions.begin() as session:
            state = await self.gate.state(session, owner)
            if state.budget_warned_on == day:
                return ""
            state.budget_warned_on = day
        return USED_UP

    async def _turn(self, owner: UUID, conversation: UUID, text: str) -> str:
        pieces = self.assistant.turn(owner, conversation, text)
        return "".join([piece async for piece in pieces])

    async def mark(
        self,
        owner: UUID,
        on: tuple[int, int] | None,
        moment: reactions.Moment,
        chosen: str = "",
        seen: bool = False,
    ) -> bool:
        """Queue the reaction of a moment on the message `on`. True when an emoji was queued.
        With `seen`, a moment without one takes the earlier reaction off."""
        if on is None:
            return False
        try:
            async with self.sessions() as session:
                sets = await reactions.load(session, owner)
            # "Stop reacting" covers the model's own choice too.
            if not any(sets.values()):
                chosen = ""
            emoji = chosen or reactions.pick(sets[moment], self.last_reaction.get(moment))
            if emoji and not chosen:
                self.last_reaction[moment] = emoji
            if emoji or seen:
                self.reacting.put_nowait((*on, emoji or ""))
            return bool(emoji)
        except Exception as error:  # A reaction is never worth losing a message for.
            log.warning("reaction not chosen: %s", type(error).__name__)
            return False

    async def send_reaction(self) -> None:
        """Send one queued reaction. It is taken off the queue first, so it is tried once."""
        try:
            recipient, message_id, emoji = await asyncio.wait_for(self.reacting.get(), EVERY)
        except TimeoutError:
            return
        assert self.channel is not None
        try:
            await self.channel.react(recipient, message_id, emoji)
        except PlatformError as error:
            log.warning("reaction not sent: %s %s", error.http_status, error.code)

    async def _last_action(self, owner: UUID) -> int:
        async with self.sessions() as session:
            query = select(func.max(AssistantAction.position))
            return await session.scalar(query.where(AssistantAction.user_id == owner)) or 0

    async def _outcome(
        self,
        owner: UUID,
        on: tuple[int, int],
        conversation: UUID,
        before: int,
        error: reactions.Error | None,
        seen: bool,
    ) -> None:
        try:
            async with self.sessions() as session:
                rows = await session.scalars(
                    select(AssistantAction)
                    .where(
                        AssistantAction.user_id == owner,
                        AssistantAction.position > before,
                        # A refused call is stored without its conversation.
                        or_(
                            AssistantAction.conversation_id == conversation,
                            AssistantAction.conversation_id.is_(None),
                        ),
                    )
                    .order_by(AssistantAction.position)
                )
                calls = [(row.tool, row.status, row.arguments) for row in rows]
            moment, chosen = reactions.outcome(calls, error)
        except Exception as failure:
            log.warning("reaction not chosen: %s", type(failure).__name__)
            return
        await self.mark(owner, on, moment, chosen, seen)

    async def answer(
        self, text: str, on: tuple[int, int] | None = None, seen: bool = False
    ) -> None:
        """Answer one thing the owner said in the channel. `on` is the chat and message."""
        owner = await self.owner()
        assert owner is not None
        conversation: UUID | None = None
        before = 0
        failed: reactions.Error | None = None
        try:
            conversation = await self.assistant.conversation(owner)
            before = await self._last_action(owner)
            said = await self._turn(owner, conversation, text)
        except budget.Spent:
            said, failed = USED_UP, "stopped"
        except Halted as error:
            said, failed = str(error), "stopped"
        except Unavailable as error:
            said, failed = str(error), "failed"
        except Exception as error:
            log.error("answer: %s", type(error).__name__)
            said, failed = "Something went wrong. Try again.", "failed"
        await self.say(owner, said)
        if on and conversation:
            await self._outcome(owner, on, conversation, before, failed, seen)

    async def handle(self, event: Event) -> None:
        owner = await self.owner()
        if owner is None or event is None:
            return
        if isinstance(event, Said) and await self._link(owner, event):
            return
        state = await self._state(owner)
        # Everyone but the linked account is ignored, without a reply.
        if event.sender != state.telegram_id:
            return
        if isinstance(event, Pressed):
            await self._press(owner, event)
        elif event.forwarded:
            await self.say(owner, FORWARDED)
        else:
            # A private chat, where the chat and the sender are one.
            on = (event.sender, event.message_id) if event.message_id else None
            if state.stopped:
                await self._reply(state.telegram_id, STOPPED)
                await self.mark(owner, on, "stopped")
            elif isinstance(event, Voice) and (refusal := self._unheard(event)):
                await self.say(owner, refusal)
                await self.mark(owner, on, "failed")
            else:
                seen = await self.mark(owner, on, "seen")
                asked = event if isinstance(event, Voice) else event.text
                self.asked.put_nowait((asked, on, seen))

    def _unheard(self, note: Voice) -> str | None:
        """Why a note is refused without downloading it."""
        if self.transcriber is None:
            return voice.OFF
        if note.seconds > self.transcriber.max_seconds:
            return too_long(self.transcriber.max_seconds)
        return voice.TOO_BIG if note.size > MAX_BYTES else None

    async def listen(
        self, note: Voice, on: tuple[int, int] | None = None, seen: bool = False
    ) -> None:
        """The audio is only held in memory, until this returns."""
        owner = await self.owner()
        assert owner is not None and self.channel is not None and self.transcriber is not None
        # Things may have changed while it waited.
        state = await self._state(owner)
        if note.sender != state.telegram_id:
            return
        if state.stopped:
            await self._reply(state.telegram_id, STOPPED)
            await self.mark(owner, on, "stopped", seen=seen)
            return
        try:
            data = await self.channel.fetch(note.file_id, MAX_BYTES)
            text = await voice.words(self.transcriber, Audio(data, "audio/ogg"))
        except PlatformError as error:
            log.warning("voice note not downloaded: %s %s", error.http_status, error.code)
            problem = voice.TOO_BIG if error.code == "too_big" else voice.NOT_FETCHED
        except Unusable as error:
            problem = str(error)
        else:
            # Shown first, so that a wrong word is seen.
            await self.say(owner, f"I heard: {visible(text)}")
            await self.answer(text, on, seen)
            return
        await self.say(owner, problem)
        await self.mark(owner, on, "failed", seen=seen)

    async def _link(self, owner: UUID, said: Said) -> bool:
        code = said.text.removeprefix("/start").strip()
        async with self.sessions.begin() as session:
            claimed = await session.scalar(
                update(AssistantState)
                .where(
                    AssistantState.user_id == owner,
                    AssistantState.link_hash == _digest(code),
                    AssistantState.link_expires_at > func.now(),
                )
                .values(
                    telegram_id=said.sender,
                    linked_at=func.now(),
                    link_hash=None,
                    link_expires_at=None,
                )
                .returning(AssistantState.user_id)
            )
        if claimed is None:
            return False
        await self.say(owner, "Telegram is linked to your assistant.")
        return True

    async def _press(self, owner: UUID, pressed: Pressed) -> None:
        try:
            status = await self.gate.decide(owner, pressed.action_id, pressed.approve)
        except Refused as error:
            said = str(error)
        else:
            said = DECIDED[status]
        await self._reply(None, said, pressed.reply_id)
        await self.deliver(owner)

    async def _reply(self, recipient: int | None, text: str, reply_id: str = "") -> None:
        """A short answer that may be lost: it is not stored."""
        if self.channel is None:
            return
        try:
            if recipient is None:
                await self.channel.answer(reply_id, text)
            else:
                await self.channel.send(recipient, text, None)
        except PlatformError as error:
            log.warning("reply not sent: %s %s", error.http_status, error.code)

    async def poll(self, stop: asyncio.Event) -> None:
        """One long poll. The position is saved before a message is acted on."""
        owner = await self.owner()
        if self.channel is None or owner is None:
            return
        state = await self._state(owner)
        receiving = asyncio.ensure_future(self.channel.receive(state.telegram_offset + 1))
        stopping = asyncio.ensure_future(stop.wait())
        await asyncio.wait([receiving, stopping], return_when=asyncio.FIRST_COMPLETED)
        stopping.cancel()
        if not receiving.done():
            receiving.cancel()
            return
        for number, event in receiving.result():
            async with self.sessions.begin() as session:
                (await self.gate.state(session, owner)).telegram_offset = number
            await self.handle(event)

    async def think(self) -> None:
        """One piece of AI work, so that a slow model never delays a reminder."""
        try:
            asked = await asyncio.wait_for(self.asked.get(), EVERY)
        except TimeoutError:
            await self.scheduled(datetime.now(UTC))
        else:
            words, on, seen = asked
            if isinstance(words, Voice):
                await self.listen(words, on, seen)
            else:
                await self.answer(words, on, seen)


async def _repeat(stop: asyncio.Event, step: Callable[[], Awaitable[None]], pause: float) -> None:
    while not stop.is_set():
        try:
            await step()
        except Exception as error:  # The database or network is away. Try again.
            log.error("worker step failed: %s", type(error).__name__)
            pause_now = max(pause, EVERY)
        else:
            pause_now = pause
        try:
            await asyncio.wait_for(stop.wait(), pause_now)
        except TimeoutError:
            pass


async def keep_lock(lock: AsyncConnection, stop: asyncio.Event) -> None:
    """A lost connection lost the lock too, and another copy may have started, so this one ends."""
    try:
        await lock.execute(select(1))
        await lock.commit()
    except Exception:
        stop.set()
        raise


async def run(
    settings: Settings,
    stop: asyncio.Event,
    *,
    channel: Channel | None = None,
    client: AsyncAnthropic | None = None,
) -> int:
    if not settings.assistant_owner:
        log.error("Set ASSISTANT_ENABLED=true and ASSISTANT_OWNER_EMAIL.")
        return 1
    engine = create_async_engine(
        settings.database_url,
        hide_parameters=True,
        pool_pre_ping=True,
        connect_args={"connect_timeout": 10},
    )
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    async with httpx.AsyncClient(timeout=30) as http, engine.connect() as lock:
        locked = await lock.scalar(select(func.pg_try_advisory_lock(ONE_COPY)))
        await lock.commit()
        if not locked:
            log.error("Another copy is running.")
            await lock.invalidate()
            code = 1
        else:
            if channel is None and settings.telegram_bot_token:
                channel = Telegram(http, settings.telegram_bot_token.get_secret_value())
            if client is None and settings.anthropic_api_key:
                client = AsyncAnthropic(
                    api_key=settings.anthropic_api_key, timeout=120, max_retries=1
                )
            updates = live.configured(settings.realtime_provider, http)
            google = Google(http, sessions, settings)
            gate = Gate(
                sessions,
                settings,
                toolbox(driver_for(settings)),
                email_sender(settings, http),
                updates,
                google,
            )
            name = settings.transcribe_provider
            ears = connect("transcribe", name, http, Transcriber) if name else None
            worker = Worker(Assistant(gate, client), channel, ears)

            async def tick() -> None:
                await keep_lock(lock, stop)
                await worker.tick(datetime.now(UTC))

            await worker.interrupted()
            await asyncio.gather(
                _repeat(stop, tick, EVERY),
                _repeat(stop, lambda: worker.poll(stop), 0 if channel else EVERY),
                _repeat(stop, worker.think, 0),
                _repeat(stop, worker.send_reaction, 0),
            )
            await lock.invalidate()
            code = 0
    await engine.dispose()
    return code
