"""One AMQP 1.0 connection: SASL sign-in, open, sessions, links, credit and settlement.

The connection reads frames from a Stream, checks each one against the order the spec gives,
and passes messages to the broker through the Node of each link. A broken frame, or a breach of
a limit, closes this connection only. Messages are never decoded here, except for requests on
$cbs and $management, and for the batch envelope and the transaction state, so the bytes that
were sent are the bytes the broker keeps.

The `$coordinator` link is answered here, not by the broker: a transaction holds the work of
the links of one connection until its discharge.
"""

from __future__ import annotations

import asyncio
import functools
import logging
from dataclasses import dataclass, field, replace
from typing import Any, Protocol, runtime_checkable

from app.cloud.bus import (
    ACCEPTED,
    RELEASED,
    Broker,
    Delivery,
    Link,
    LinkRefused,
    Node,
    Outcome,
    Peer,
)
from app.cloud.bus.batch import BATCH_FORMAT, split_batch
from app.cloud.bus.codec import (
    CodecError,
    Described,
    Message,
    Symbol,
    UByte,
    UInt,
    ULong,
    UShort,
    decode_message,
    encode_message,
)
from app.cloud.bus.frames import (
    FRAME_AMQP,
    FRAME_SASL,
    HEADER_AMQP,
    HEADER_SASL,
    MAX_FRAME_BYTES,
    SOURCE,
    TARGET,
    Frame,
    FrameError,
    Performative,
    decode_frame,
    encode_frame,
    frame_size,
    sasl_mechanisms,
    terminus,
)
from app.cloud.bus.sessions import LOCKED_UNTIL, SESSION_FILTER
from app.cloud.bus.transactions import (
    NOT_ALLOWED,
    ONE_ENTITY,
    TRANSACTIONAL,
    UNKNOWN_TXN,
    Coordinator,
    Transactions,
    add_send,
    add_settle,
    declared_state,
    transactional_state,
)

log = logging.getLogger("app.cloud.bus")

MECHANISMS = ("ANONYMOUS", "PLAIN", "MSSBCBS")
SASL_SECONDS = 10
IDLE_MS = 60000
IDLE_SECONDS = IDLE_MS / 1000
CHANNEL_MAX = 255
HANDLE_MAX = 255
LINKS_MAX = 256
INCOMING_WINDOW = 2048
OUTGOING_WINDOW = 2048
LINK_CREDIT = 10
MIN_FRAME = 512
# Room kept in each frame for the performative, so a chunk of a message always fits.
CHUNK_OVERHEAD = 256
MAX_MESSAGE_BYTES = 1024 * 1024
COORDINATOR = "$coordinator"
COORDINATOR_DESCRIPTOR = 0x30
SOURCE_DESCRIPTOR = 0x28
FILTER_INDEX = 7
FRAMING = "amqp:connection:framing-error"
DECODE = "amqp:decode-error"
ILLEGAL = "amqp:illegal-state"
INVALID = "amqp:invalid-field"
INTERNAL = "amqp:internal-error"
LIMIT = "amqp:resource-limit-exceeded"
NOT_FOUND = "amqp:not-found"
UNAUTHORIZED = "amqp:unauthorized-access"
IDLE_DESCRIPTION = "No frame received for the idle timeout."


@runtime_checkable
class _WaitingNode(Protocol):
    """A node that may wait in `open` before its attach is answered. Nodes without
    `opens_later` set are answered at once."""

    opens_later: bool

    async def open(self) -> None: ...


class Stream(Protocol):
    """The bytes of one connection: TCP, or WebSocket frames that carry AMQP."""

    async def read_exactly(self, count: int) -> bytes: ...

    def write(self, data: bytes) -> None: ...

    async def drain(self) -> None: ...

    def close(self) -> None: ...


class ProtocolError(Exception):
    """The peer broke a rule. The connection sends this error and closes."""

    def __init__(self, condition: str, description: str) -> None:
        super().__init__(description)
        self.condition = condition
        self.description = description


@dataclass(eq=False)
class _Session:
    channel: int
    next_incoming_id: int
    outgoing_window: int = 0
    next_outgoing_id: int = 0
    next_delivery: int = 0
    # Transfers the client may still send on this session before our next flow.
    inbound_left: int = INCOMING_WINDOW
    links: dict[int, _LinkState] = field(default_factory=dict)
    # Deliveries sent to the client and not yet settled, by delivery-id.
    sent: dict[int, tuple[_LinkState, Delivery]] = field(default_factory=dict)
    window: asyncio.Event = field(default_factory=asyncio.Event)


@dataclass(eq=False)
class _LinkState:
    link: Link
    node: Node
    handle: int
    client_sends: bool
    session: _Session
    rcv_mode: int
    sender_settled: bool
    delivery_count: int = 0
    credit: int = 0
    tags: int = 0
    partial: bytearray | None = None
    partial_id: int = 0
    partial_tag: bytes = b""
    partial_settled: bool = False
    partial_format: int = 0
    partial_txn: bytes | None = None
    credit_ready: asyncio.Event = field(default_factory=asyncio.Event)
    # A drain is asked for by the client: use the credit now, then give back what is left.
    drain: bool = False
    drain_event: asyncio.Event = field(default_factory=asyncio.Event)
    pump: asyncio.Task[None] | None = None
    closed: bool = False


class Connection:
    """Serves one client until it closes, the idle timeout passes, or a rule is broken."""

    def __init__(self, stream: Stream, broker: Broker, container: str) -> None:
        self._stream = stream
        self._broker = broker
        self._container = container
        self._peer = Peer()
        self._sessions: dict[int, _Session] = {}
        self._replies: dict[str, asyncio.Queue[Message]] = {}
        self._remote_max_frame = MAX_FRAME_BYTES
        self._write_lock = asyncio.Lock()
        self._opened = False
        self._closed = False
        self._beat: asyncio.Task[None] | None = None
        self._transactions = Transactions()
        self._coordinator: Node = Coordinator(self._transactions)  # type: ignore[assignment]

    async def serve(self) -> None:
        """Runs the connection until it ends. Every error ends this connection only."""
        try:
            await self._handshake()
            await self._loop()
        except (EOFError, ConnectionError):
            pass
        except ProtocolError as error:
            await self._fail(error.condition, error.description)
        except FrameError as error:
            await self._fail(FRAMING, str(error))
        finally:
            await self._teardown()

    # Handshake

    async def _handshake(self) -> None:
        # The open comes right after sign-in, and it counts in the same time, so a client
        # that signs in and then stops talking cannot hold the connection.
        try:
            async with asyncio.timeout(SASL_SECONDS):
                await self._sign_in()
                await self._open()
        except TimeoutError:
            raise ProtocolError(UNAUTHORIZED, "The sign-in took too long.") from None

    async def _sign_in(self) -> None:
        if await self._stream.read_exactly(8) != HEADER_SASL:
            await self._send(HEADER_SASL)
            raise ProtocolError(FRAMING, "The connection must start with the SASL header.")
        await self._send(HEADER_SASL)
        await self._send(encode_frame(0, sasl_mechanisms(list(MECHANISMS)), FRAME_SASL))
        frame = await self._read_frame()
        if frame.kind != FRAME_SASL or frame.performative is None:
            raise ProtocolError(UNAUTHORIZED, "The sign-in must be a SASL init frame.")
        if frame.performative.name != "sasl-init":
            raise ProtocolError(UNAUTHORIZED, "The sign-in must be a SASL init frame.")
        identity = await self._check_sign_in(frame.performative.fields)
        code = 0 if identity is not None else 1
        outcome = Performative("sasl-outcome", {"code": UByte(code)})
        await self._send(encode_frame(0, outcome, FRAME_SASL))
        if identity is None:
            raise ProtocolError(UNAUTHORIZED, "The sign-in was refused.")
        self._peer.identity = identity
        if await self._stream.read_exactly(8) != HEADER_AMQP:
            raise ProtocolError(FRAMING, "The AMQP header is not right.")
        await self._send(HEADER_AMQP)

    async def _check_sign_in(self, fields: dict[str, Any]) -> object | None:
        mechanism = str(fields["mechanism"] or "")
        if mechanism not in MECHANISMS:
            return None
        response = fields["initial_response"]
        self._peer.mechanism = mechanism
        try:
            return await self._broker.sign_in(
                mechanism, None if response is None else bytes(response)
            )
        except Exception as error:
            log.error("sign-in failed: %s", type(error).__name__)
            return None

    async def _open(self) -> None:
        frame = await self._read_frame()
        if frame.kind != FRAME_AMQP or frame.performative is None:
            raise ProtocolError(ILLEGAL, "The first frame after sign-in must be open.")
        if frame.performative.name != "open":
            raise ProtocolError(ILLEGAL, "The first frame after sign-in must be open.")
        fields = frame.performative.fields
        remote = int(fields["max_frame_size"])
        if remote < MIN_FRAME:
            raise ProtocolError(FRAMING, "The max frame size is too small.")
        self._remote_max_frame = min(remote, MAX_FRAME_BYTES)
        self._opened = True
        reply = Performative(
            "open",
            {
                "container_id": self._container,
                "max_frame_size": UInt(MAX_FRAME_BYTES),
                "channel_max": UShort(CHANNEL_MAX),
                "idle_timeout": UInt(IDLE_MS),
            },
        )
        await self._send(encode_frame(0, reply))
        idle = int(fields["idle_timeout"] or 0)
        if idle:
            # The client wants a frame at least this often, so we send empty ones at half that.
            self._beat = asyncio.create_task(self._heartbeat(idle / 2000))

    async def _heartbeat(self, seconds: float) -> None:
        while True:
            await asyncio.sleep(seconds)
            await self._send(encode_frame(0))

    # Frames

    async def _read_frame(self) -> Frame:
        prefix = await self._stream.read_exactly(4)
        size = frame_size(prefix)
        return decode_frame(prefix + await self._stream.read_exactly(size - 4))

    async def _loop(self) -> None:
        while not self._closed:
            try:
                frame = await asyncio.wait_for(self._read_frame(), IDLE_SECONDS)
            except TimeoutError:
                raise ProtocolError(LIMIT, IDLE_DESCRIPTION) from None
            await self._dispatch(frame)

    async def _dispatch(self, frame: Frame) -> None:
        performative = frame.performative
        if performative is None:
            return
        if frame.kind != FRAME_AMQP:
            raise ProtocolError(ILLEGAL, "A SASL frame came after sign-in.")
        name = performative.name
        if name == "open":
            raise ProtocolError(ILLEGAL, "The connection is already open.")
        if name == "close":
            await self._send(encode_frame(0, Performative("close", {})))
            self._closed = True
            return
        if name == "begin":
            await self._begin(frame.channel, performative)
            return
        session = self._sessions.get(frame.channel)
        if session is None:
            raise ProtocolError(ILLEGAL, "No session is open on this channel.")
        await self._dispatch_session(session, performative)

    async def _dispatch_session(self, session: _Session, p: Performative) -> None:
        if p.name == "attach":
            await self._attach(session, p)
        elif p.name == "flow":
            self._flow(session, p)
        elif p.name == "transfer":
            await self._transfer(session, p)
        elif p.name == "disposition":
            await self._on_disposition(session, p)
        elif p.name == "detach":
            await self._on_detach(session, p)
        elif p.name == "end":
            await self._on_end(session)
        else:
            raise ProtocolError(ILLEGAL, "The performative is not for a session.")

    async def _begin(self, channel: int, p: Performative) -> None:
        if channel in self._sessions or channel > CHANNEL_MAX:
            raise ProtocolError(ILLEGAL, "This channel cannot begin a session.")
        if p.fields["remote_channel"] is not None:
            raise ProtocolError(ILLEGAL, "The server does not begin sessions.")
        session = _Session(
            channel=channel,
            next_incoming_id=_need(p.fields, "next_outgoing_id"),
            outgoing_window=_need(p.fields, "incoming_window"),
        )
        _set_window(session)
        self._sessions[channel] = session
        reply = Performative(
            "begin",
            {
                "remote_channel": UShort(channel),
                "next_outgoing_id": UInt(0),
                "incoming_window": UInt(INCOMING_WINDOW),
                "outgoing_window": UInt(OUTGOING_WINDOW),
                "handle_max": UInt(HANDLE_MAX),
            },
        )
        await self._send(encode_frame(channel, reply))

    async def _on_end(self, session: _Session) -> None:
        for state in list(session.links.values()):
            await self._close_link(state)
        self._sessions.pop(session.channel, None)
        await self._send(encode_frame(session.channel, Performative("end", {})))

    # Links

    async def _attach(self, session: _Session, p: Performative) -> None:
        fields = p.fields
        handle = _need(fields, "handle")
        if handle > HANDLE_MAX or handle in session.links:
            raise ProtocolError(INVALID, "The handle is not free.")
        if sum(len(s.links) for s in self._sessions.values()) >= LINKS_MAX:
            raise ProtocolError(LIMIT, "Too many links are open on this connection.")
        client_sends = not bool(fields["role"])
        state = _LinkState(
            link=_link_of(fields, client_sends, self._peer),
            node=_NO_NODE,
            handle=handle,
            client_sends=client_sends,
            session=session,
            # We settle a client's send at once, whatever mode it asks for: the SDK waits for that.
            rcv_mode=0 if client_sends else int(fields["rcv_settle_mode"] or 0),
            sender_settled=int(fields["snd_settle_mode"] or 0) == 1,
        )
        if _is_coordinator(fields["target"]):
            if not client_sends:
                return await self._refuse(
                    state, fields, NOT_ALLOWED, "The coordinator takes no reads."
                )
            state.link.address = COORDINATOR
            state.node = self._coordinator
        else:
            try:
                state.node = await self._open_node(state.link)
            except LinkRefused as refused:
                return await self._refuse(state, fields, refused.condition, refused.description)
        session.links[handle] = state
        state.link._close = functools.partial(self._close_link, state)
        node = state.node
        if isinstance(node, _WaitingNode) and node.opens_later:
            # A node that may wait is opened in a task, so the loop goes on meanwhile.
            state.pump = asyncio.create_task(self._open_later(state, fields, node))
            return
        await self._answer_attach(state, fields)

    async def _open_later(
        self, state: _LinkState, fields: dict[str, Any], node: _WaitingNode
    ) -> None:
        """Opens a node that may wait, then answers the attach. A refusal or a failure is answered
        with a detach, and the link goes."""
        try:
            await node.open()
        except LinkRefused as refused:
            condition, description = refused.condition, refused.description
        except Exception as error:
            log.error("open failed: %s", type(error).__name__)
            condition, description = INTERNAL, "The server failed."
        else:
            return await self._answer_attach(state, fields)
        state.session.links.pop(state.handle, None)
        state.closed = True
        await self._refuse(state, fields, condition, description)
        await self._close_node(state)

    async def _answer_attach(self, state: _LinkState, fields: dict[str, Any]) -> None:
        accepted = getattr(state.node, "accepted_session", None)
        reply = _attach_reply(state, fields, accepted)
        await self._send(encode_frame(state.session.channel, reply))
        if state.client_sends:
            await self._grant(state)
        else:
            state.pump = asyncio.create_task(self._pump(state))

    async def _refuse(
        self, state: _LinkState, fields: dict[str, Any], condition: str, description: str
    ) -> None:
        await self._send(encode_frame(state.session.channel, _attach_reply(state, fields)))
        await self._send_detach(state, condition, description)

    async def _open_node(self, link: Link) -> Node:
        if not link.address:
            raise LinkRefused(NOT_FOUND, "The link has no address.")
        try:
            return await self._broker.attach(link)
        except LinkRefused:
            raise
        except Exception as error:
            log.error("attach failed: %s", type(error).__name__)
            raise LinkRefused(INTERNAL, "The server failed.") from None

    async def _on_detach(self, session: _Session, p: Performative) -> None:
        state = session.links.get(_need(p.fields, "handle"))
        if state is None:
            raise ProtocolError(INVALID, "No link has this handle.")
        await self._close_link(state)

    async def _close_link(
        self, state: _LinkState, condition: str = "", description: str = ""
    ) -> None:
        """Ends a link once: tells the client, and lets the node go."""
        if state.closed:
            return
        state.closed = True
        session = state.session
        session.links.pop(state.handle, None)
        for number, (owner, _) in list(session.sent.items()):
            if owner is state:
                del session.sent[number]
        if state.pump is not None and state.pump is not asyncio.current_task():
            state.pump.cancel()
        await self._send_detach(state, condition, description)
        await self._close_node(state)

    async def _send_detach(self, state: _LinkState, condition: str, description: str) -> None:
        error = _error(condition, description) if condition else None
        fields = {"handle": UInt(state.handle), "closed": True, "error": error}
        await self._send(encode_frame(state.session.channel, Performative("detach", fields)))

    async def _close_node(self, state: _LinkState) -> None:
        try:
            await state.node.close()
        except Exception as error:
            log.error("node close failed: %s", type(error).__name__)

    # Credit and transfers to the client

    def _flow(self, session: _Session, p: Performative) -> None:
        fields = p.fields
        if fields["next_incoming_id"] is not None:
            # The window the client allows, counted from the next transfer we will send.
            window = _need(fields, "next_incoming_id") + _need(fields, "incoming_window")
            session.outgoing_window = window - session.next_outgoing_id
            _set_window(session)
        if fields["handle"] is None:
            return
        state = session.links.get(int(fields["handle"]))
        if state is None:
            raise ProtocolError(INVALID, "No link has this handle.")
        if state.client_sends:
            return
        credit = int(fields["delivery_count"] or 0) + int(fields["link_credit"] or 0)
        state.credit = max(0, credit - state.delivery_count)
        if fields["drain"]:
            state.drain = True
            state.drain_event.set()
        if state.credit or state.drain:
            state.credit_ready.set()
        else:
            state.credit_ready.clear()

    async def _pump(self, state: _LinkState) -> None:
        """Sends the node's deliveries to a client that receives, as its credit allows."""
        while True:
            await state.credit_ready.wait()
            await state.session.window.wait()
            try:
                if state.drain:
                    await self._drain(state)
                elif state.credit > 0:
                    await self._serve(state)
            except LinkRefused as refused:
                await self._close_link(state, refused.condition, refused.description)
                return
            except Exception as error:
                log.error("take failed: %s", type(error).__name__)
                await self._close_link(state, INTERNAL, "The server failed.")
                return

    async def _serve(self, state: _LinkState) -> None:
        if state.node.requests:
            batch = [await self._reply_delivery(state)]
        else:
            batch = await self._take(state)
        for delivery in batch:
            await self._send_delivery(state, delivery)

    async def _take(self, state: _LinkState) -> list[Delivery]:
        """Waits for messages, unless a drain comes first. A drain gives back an empty list."""
        taking = asyncio.ensure_future(state.node.take(state.credit))
        draining = asyncio.ensure_future(state.drain_event.wait())
        try:
            await asyncio.wait({taking, draining}, return_when=asyncio.FIRST_COMPLETED)
        except BaseException:
            taking.cancel()
            draining.cancel()
            raise
        draining.cancel()
        if taking.done():
            return taking.result()
        # A take that the drain cut short may have taken rows already. Their lease ends later.
        taking.cancel()
        return []

    async def _drain(self, state: _LinkState) -> None:
        """Sends what is ready, then gives back the credit it did not use, as the spec asks."""
        if state.credit > 0 and not state.node.requests:
            for delivery in await state.node.poll(state.credit):
                await self._send_delivery(state, delivery)
        state.delivery_count += state.credit
        state.credit = 0
        state.drain = False
        state.drain_event.clear()
        state.credit_ready.clear()
        await self._send_flow(state)

    async def _reply_delivery(self, state: _LinkState) -> Delivery:
        reply = await self._replies_for(state.link.address).get()
        state.tags += 1
        return Delivery(tag=str(state.tags).encode(), payload=encode_message(reply))

    async def _send_delivery(self, state: _LinkState, delivery: Delivery) -> None:
        session = state.session
        delivery.number = session.next_delivery
        session.next_delivery += 1
        if not state.sender_settled:
            session.sent[delivery.number] = (state, delivery)
        size = min(self._remote_max_frame, MAX_FRAME_BYTES) - CHUNK_OVERHEAD
        pieces = [
            delivery.payload[at : at + size] for at in range(0, len(delivery.payload), size)
        ] or [b""]
        for index, piece in enumerate(pieces):
            first = index == 0
            await session.window.wait()
            fields = {
                "handle": UInt(state.handle),
                "delivery_id": UInt(delivery.number) if first else None,
                "delivery_tag": delivery.tag if first else None,
                "message_format": UInt(0) if first else None,
                "settled": state.sender_settled,
                "more": index < len(pieces) - 1,
            }
            transfer = Performative("transfer", fields, piece)
            await self._send(encode_frame(session.channel, transfer))
            session.next_outgoing_id += 1
            session.outgoing_window -= 1
            _set_window(session)
        state.delivery_count += 1
        state.credit = max(0, state.credit - 1)
        if state.credit == 0 and not state.drain:
            state.credit_ready.clear()

    async def _on_disposition(self, session: _Session, p: Performative) -> None:
        fields = p.fields
        if not fields["role"]:
            return
        first = _need(fields, "first")
        last = first if fields["last"] is None else int(fields["last"])
        # Only numbers we sent can be settled, so the loop is over those, not over the range.
        outcome = _outcome(fields["state"])
        for number in sorted(n for n in session.sent if first <= n <= last):
            if outcome is None and not fields["settled"]:
                # A non-final update, such as the received state: the delivery stays open.
                continue
            entry = session.sent.pop(number, None)
            if entry is None:
                continue
            state, delivery = entry
            if outcome is not None and outcome.txn:
                self._hold_settlement(state, delivery, outcome)
            elif outcome is not None:
                await self._settle(state, delivery, outcome)
            if not fields["settled"] and state.rcv_mode == 1 and outcome is not None:
                # Second mode: the client has said what it did, so we settle now with the same
                # outcome and no error: the SDK reads an error in the acknowledgement as a failure.
                ack = replace(outcome, condition="", description="", info=None, txn=b"")
                await self._send_disposition(session, False, number, True, ack)

    def _hold_settlement(self, state: _LinkState, delivery: Delivery, outcome: Outcome) -> None:
        """A settlement inside a transaction waits for its discharge. An unknown transaction is
        ignored, and the message stays held until its lease ends."""
        txn = self._transactions.get(outcome.txn)
        if txn is None or not self._transactions.bind(txn, state.link.address):
            return
        plain = replace(outcome, txn=b"")
        add_settle(
            txn,
            functools.partial(state.node.settle, delivery, plain),
            functools.partial(state.node.settle, delivery, RELEASED),
        )

    async def _settle(self, state: _LinkState, delivery: Delivery, outcome: Outcome) -> None:
        try:
            await state.node.settle(delivery, outcome)
        except Exception as error:
            log.error("settle failed: %s", type(error).__name__)

    # Transfers from the client

    async def _transfer(self, session: _Session, p: Performative) -> None:
        fields = p.fields
        state = session.links.get(_need(fields, "handle"))
        if state is None or not state.client_sends:
            raise ProtocolError(ILLEGAL, "The transfer is not on a sending link.")
        if session.inbound_left <= 0:
            # The client sent past the window we gave it, which the spec does not allow.
            raise ProtocolError(LIMIT, "The session window is used up.")
        session.inbound_left -= 1
        session.next_incoming_id += 1
        if state.partial is None:
            if fields["delivery_id"] is None or fields["delivery_tag"] is None:
                raise ProtocolError(INVALID, "The first transfer has no delivery id or tag.")
            state.partial = bytearray()
            state.partial_id = int(fields["delivery_id"])
            state.partial_tag = bytes(fields["delivery_tag"])
            state.partial_settled = bool(fields["settled"])
            state.partial_format = int(fields["message_format"] or 0)
            state.partial_txn = _txn_of(fields["state"])
        state.partial += p.payload
        if len(state.partial) > MAX_MESSAGE_BYTES:
            state.partial = None
            await self._close_link(state, LIMIT, "The message is too big.")
            return
        if fields["aborted"]:
            state.partial = None
            return
        if fields["more"]:
            return
        payload = bytes(state.partial)
        state.partial = None
        state.delivery_count += 1
        await self._receive(
            state,
            state.partial_id,
            payload,
            state.partial_settled,
            state.partial_format,
            state.partial_txn,
        )
        await self._grant(state)

    async def _receive(
        self,
        state: _LinkState,
        number: int,
        payload: bytes,
        settled: bool,
        message_format: int,
        txn: bytes | None,
    ) -> None:
        """Gives one whole message to the node, then tells the client what became of it."""
        try:
            outcome = await self._deliver(state, payload, settled, message_format, txn)
        except CodecError:
            outcome = Outcome("rejected", DECODE, "The message is not valid.")
        except Exception as error:
            log.error("send failed: %s", type(error).__name__)
            outcome = Outcome("rejected", INTERNAL, "The server failed.")
        if not settled:
            await self._send_disposition(state.session, True, number, True, outcome)

    async def _deliver(
        self,
        state: _LinkState,
        payload: bytes,
        settled: bool,
        message_format: int,
        txn: bytes | None,
    ) -> Outcome:
        if state.node.requests:
            return await self._serve_request(state, payload)
        if txn is not None:
            return self._hold_send(state, payload, settled, message_format, txn)
        return await self._send_now(state, payload, settled, message_format)

    async def _send_now(
        self, state: _LinkState, payload: bytes, settled: bool, message_format: int
    ) -> Outcome:
        if message_format == BATCH_FORMAT:
            return await state.node.send_batch(split_batch(payload), settled)
        return await state.node.send(payload, settled)

    def _hold_send(
        self,
        state: _LinkState,
        payload: bytes,
        settled: bool,
        message_format: int,
        txn_id: bytes,
    ) -> Outcome:
        """A send inside a transaction is kept until its discharge.
        Only one entity may take part."""
        txn = self._transactions.get(txn_id)
        if txn is None:
            return Outcome("rejected", UNKNOWN_TXN, "The transaction is not known.")
        if not self._transactions.bind(txn, state.link.address):
            return Outcome("rejected", NOT_ALLOWED, ONE_ENTITY)
        add_send(
            txn,
            functools.partial(self._send_now, state, payload, settled, message_format),
        )
        return Outcome("accepted", txn=txn_id)

    async def _serve_request(self, state: _LinkState, payload: bytes) -> Outcome:
        reply = await state.node.request(decode_message(payload))
        self._replies_for(state.link.address).put_nowait(reply)
        return ACCEPTED

    async def _grant(self, state: _LinkState) -> None:
        if state.closed:
            return
        # The client may send a full window again, counted from the next transfer.
        state.session.inbound_left = INCOMING_WINDOW
        fields = {
            **_window_fields(state.session),
            "handle": UInt(state.handle),
            "delivery_count": UInt(state.delivery_count),
            "link_credit": UInt(LINK_CREDIT),
        }
        await self._send(encode_frame(state.session.channel, Performative("flow", fields)))

    async def _send_flow(self, state: _LinkState) -> None:
        """Our flow on a link we send on: the delivery count, and no credit left."""
        fields = {
            **_window_fields(state.session),
            "handle": UInt(state.handle),
            "delivery_count": UInt(state.delivery_count),
            "link_credit": UInt(0),
        }
        await self._send(encode_frame(state.session.channel, Performative("flow", fields)))

    async def _send_disposition(
        self, session: _Session, role: bool, number: int, settled: bool, outcome: Outcome | None
    ) -> None:
        state = None if outcome is None else _state(outcome)
        fields = {"role": role, "first": UInt(number), "settled": settled, "state": state}
        await self._send(encode_frame(session.channel, Performative("disposition", fields)))

    def _replies_for(self, address: str) -> asyncio.Queue[Message]:
        return self._replies.setdefault(address, asyncio.Queue())

    # Teardown and errors

    async def _fail(self, condition: str, description: str) -> None:
        if not self._opened:
            return
        try:
            error = _error(condition, description)
            await self._send(encode_frame(0, Performative("close", {"error": error})))
        except (ConnectionError, EOFError, OSError):
            pass
        self._closed = True

    async def _teardown(self) -> None:
        if self._beat is not None:
            self._beat.cancel()
        states = [s for session in self._sessions.values() for s in session.links.values()]
        pumps = [state.pump for state in states if state.pump is not None]
        for state in states:
            state.closed = True
        for pump in pumps:
            pump.cancel()
        await asyncio.gather(*pumps, *([self._beat] if self._beat else []), return_exceptions=True)
        # An open transaction ends with the connection: its settlements go back, its sends go.
        await self._transactions.roll_back_all()
        for state in states:
            await self._close_node(state)
        self._stream.close()

    async def _send(self, data: bytes) -> None:
        async with self._write_lock:
            self._stream.write(data)
            await self._stream.drain()


class _NoNode:
    """Placeholder until the broker returns a node, so that the link state is always complete."""

    requests = False


_NO_NODE: Any = _NoNode()


def _entity_path(address: str) -> str:
    """The path of an address. The official SDK names a sender's target as amqps://host/queue, and
    the broker routes by the path alone."""
    scheme, separator, rest = address.partition("://")
    if separator and scheme in ("amqp", "amqps"):
        return rest.partition("/")[2]
    return address


def _link_of(fields: dict[str, Any], client_sends: bool, peer: Peer) -> Link:
    address_of = TARGET if client_sends else SOURCE
    end = terminus(fields["target"] if client_sends else fields["source"], address_of)
    return Link(
        name=str(fields["name"] or ""),
        address=_entity_path(str(end.get("address") or "")),
        role="send" if client_sends else "receive",
        filters={} if client_sends else _filters(fields["source"]),
        peer=peer,
        snd_settle_mode=int(fields["snd_settle_mode"] or 0),
        rcv_settle_mode=int(fields["rcv_settle_mode"] or 0),
    )


def _is_coordinator(target: Any) -> bool:
    return isinstance(target, Described) and target.descriptor == COORDINATOR_DESCRIPTOR


def _need(fields: dict[str, Any], key: str) -> int:
    value = fields[key]
    if value is None:
        raise ProtocolError(INVALID, f"The field {key} is missing.")
    return int(value)


def _set_window(session: _Session) -> None:
    if session.outgoing_window > 0:
        session.window.set()
    else:
        session.window.clear()


def _window_fields(session: _Session) -> dict[str, Any]:
    return {
        "next_incoming_id": UInt(session.next_incoming_id),
        "incoming_window": UInt(INCOMING_WINDOW),
        "next_outgoing_id": UInt(session.next_outgoing_id),
        "outgoing_window": UInt(OUTGOING_WINDOW),
    }


def _filters(source: Any) -> dict[str, Any]:
    found = terminus(source, SOURCE).get("filter")
    return found if isinstance(found, dict) else {}


def _attach_reply(
    state: _LinkState, fields: dict[str, Any], accepted: tuple[str, int] | None = None
) -> Performative:
    """Our half of the link. We send when the client receives, so we are the sender then.

    When a session was accepted, the reply names it in the source's filter, and gives the lock
    time as the client's property.
    """
    if state.client_sends:
        snd_mode = int(fields["snd_settle_mode"] or 0)
        initial = None
    else:
        snd_mode = 1 if state.sender_settled else 0
        initial = UInt(0)
    source = fields["source"]
    properties: dict[str, Any] | None = None
    if accepted is not None:
        session_id, locked_until = accepted
        source = _with_session(source, session_id)
        properties = {Symbol(LOCKED_UNTIL): locked_until}
    reply = {
        "name": fields["name"],
        "handle": UInt(state.handle),
        "role": state.client_sends,
        "snd_settle_mode": UByte(snd_mode),
        "rcv_settle_mode": UByte(state.rcv_mode),
        "source": source,
        "target": fields["target"],
        "initial_delivery_count": initial,
        "properties": properties,
    }
    return Performative("attach", reply)


def _with_session(source: Any, session_id: str) -> Described:
    """The source of the reply, with the accepted session id in its filter."""
    items: list[Any] = []
    if isinstance(source, Described) and isinstance(source.value, list):
        items = list(source.value)
    items += [None] * max(0, FILTER_INDEX + 1 - len(items))
    filters = dict(items[FILTER_INDEX]) if isinstance(items[FILTER_INDEX], dict) else {}
    filters[Symbol(SESSION_FILTER)] = session_id
    items[FILTER_INDEX] = filters
    return Described(ULong(SOURCE_DESCRIPTOR), items)


def _txn_of(value: Any) -> bytes | None:
    """The transaction a transfer or a settlement names, or None when it names none."""
    if not isinstance(value, Described) or value.descriptor != TRANSACTIONAL:
        return None
    items = value.value if isinstance(value.value, list) else []
    return bytes(items[0]) if items and isinstance(items[0], bytes | bytearray) else None


def _error(condition: str, description: str, info: dict[str, Any] | None = None) -> Described:
    values = {Symbol(name): value for name, value in (info or {}).items()}
    return Described(ULong(0x1D), [Symbol(condition), description or None, values or None])


def _state(outcome: Outcome) -> Described:
    if outcome.state == "declared":
        return declared_state(outcome.txn)
    inner = _plain_state(outcome)
    if outcome.txn:
        return transactional_state(outcome.txn, inner)
    return inner


def _plain_state(outcome: Outcome) -> Described:
    if outcome.state == "accepted":
        return Described(ULong(0x24), [])
    if outcome.state == "released":
        return Described(ULong(0x26), [])
    if outcome.state == "modified":
        changes = outcome.changes or None
        return Described(ULong(0x27), [outcome.failed, outcome.undeliverable, changes])
    error = None
    if outcome.condition:
        error = _error(outcome.condition, outcome.description, outcome.info)
    return Described(ULong(0x25), [error])


def _outcome(value: Any) -> Outcome | None:
    """Reads the delivery state the client sent. Received and unknown states give nothing."""
    if not isinstance(value, Described) or not isinstance(value.descriptor, int):
        return None
    code = int(value.descriptor)
    items = value.value if isinstance(value.value, list) else []
    if code == TRANSACTIONAL:
        inner = _outcome(items[1]) if len(items) > 1 else None
        if inner is None:
            return None
        return replace(inner, txn=_txn_of(value) or b"")
    if code == 0x24:
        return ACCEPTED
    if code == 0x26:
        return RELEASED
    if code == 0x25:
        condition, description, info = _error_of(items[0] if items else None)
        return Outcome("rejected", condition, description, info=info)
    if code == 0x27:
        failed = bool(items[0]) if items else False
        undeliverable = bool(items[1]) if len(items) > 1 else False
        changes = items[2] if len(items) > 2 and isinstance(items[2], dict) else {}
        return Outcome("modified", failed=failed, undeliverable=undeliverable, changes=changes)
    return None


def _error_of(value: Any) -> tuple[str, str, dict[str, Any]]:
    if not isinstance(value, Described) or not isinstance(value.value, list):
        return "", "", {}
    items = value.value + [None, None, None]
    info = {str(key): item for key, item in items[2].items()} if isinstance(items[2], dict) else {}
    return str(items[0] or ""), str(items[1] or ""), info


__all__ = [
    "Connection",
    "LIMIT",
    "MAX_MESSAGE_BYTES",
    "MECHANISMS",
    "ProtocolError",
    "Stream",
]
