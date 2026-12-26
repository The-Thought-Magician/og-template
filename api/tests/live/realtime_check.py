"""A check of a real Pusher Channels server, ours or Pusher's, from the protocol, REST and
webhook pages. It is not part of the normal test run.

    cd api && uv run python -m tests.live.realtime_check

It reads the same PUSHER_* settings as the app, from the environment or api/.env. The server needs
client messages and user sign-in switched on. Never point it at an app that has real users.

REALTIME_CHECK_CONNECTIONS  how many connections to open at once (default 2000)
REALTIME_CHECK_RESTART      a command that restarts the server, such as
                            "docker restart og-live-sockudo-1"
REALTIME_CHECK_CONTAINER    the container whose memory is read with docker stats
REALTIME_CHECK_HOOK         "host:port" to listen on for webhooks. The server must already send
                            all of them to that port.

A check whose setting is missing is reported as NOTRUN, never as passed.
"""

import asyncio
import base64
import hashlib
import hmac
import json
import os
import resource
import secrets
import shlex
import sys
import threading
import time
import traceback
import uuid
from collections.abc import Callable, Coroutine
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Self
from urllib.parse import urlencode, urlsplit

import httpx
import nacl.secret
import pusher
import websockets

from app.platforms.realtime import Member, Message
from app.platforms.realtime.pusher import Pusher, connect

CONNECTIONS = int(os.environ.get("REALTIME_CHECK_CONNECTIONS", "2000"))
RESTART = os.environ.get("REALTIME_CHECK_RESTART")
CONTAINER = os.environ.get("REALTIME_CHECK_CONTAINER")
HOOK = os.environ.get("REALTIME_CHECK_HOOK")

ours = connect(httpx.AsyncClient())
assert isinstance(ours, Pusher)
APP, KEY, SECRET = ours.app_id, ours.key, ours.secret.get_secret_value()
HTTP = ours.api_url
WS = f"{ours.ws_url}/app/{KEY}?protocol=7&client=check&version=1.0"
RUN = uuid.uuid4().hex[:6]
address = urlsplit(HTTP)
server = pusher.Pusher(
    app_id=APP,
    key=KEY,
    secret=SECRET,
    ssl=address.scheme == "https",
    host=address.hostname,
    port=address.port,
    encryption_master_key_base64=base64.b64encode(secrets.token_bytes(32)).decode(),
    timeout=10,
)
hooks: list[dict[str, Any]] = []
measured: dict[str, str] = {}

Event = dict[str, Any]


class NotRun(Exception):
    pass


class Hook(BaseHTTPRequestHandler):
    def do_POST(self) -> None:
        body = self.rfile.read(int(self.headers["Content-Length"]))
        mac = hmac.new(SECRET.encode(), body, hashlib.sha256).hexdigest()
        good = mac == self.headers.get("X-Pusher-Signature")
        for event in json.loads(body)["events"]:
            hooks.append(dict(event, signed=good and self.headers.get("X-Pusher-Key") == KEY))
        self.send_response(200)
        self.end_headers()

    def log_message(self, format: str, *args: object) -> None:
        pass


class Client:
    socket: websockets.ClientConnection
    id: str
    timeout: int
    shared: str

    async def __aenter__(self) -> Self:
        self.socket = await websockets.connect(WS, open_timeout=10, max_size=2**22)
        hello = await self.until("pusher:connection_established")
        self.id, self.timeout = hello["data"]["socket_id"], hello["data"]["activity_timeout"]
        return self

    async def __aexit__(self, *ignored: object) -> None:
        await self.socket.close()

    async def next(self, seconds: float = 3) -> Event:
        message: Event = json.loads(await asyncio.wait_for(self.socket.recv(), seconds))
        if isinstance(message.get("data"), str):
            try:
                message["data"] = json.loads(message["data"])
            except ValueError:
                pass
        return message

    async def until(self, *events: str, seconds: float = 4) -> Event:
        seen: list[str] = []
        end = time.time() + seconds
        try:
            while True:
                message = await self.next(max(0.05, end - time.time()))
                seen.append(message["event"])
                if message["event"] in events:
                    return message
        except TimeoutError:
            raise AssertionError(f"no {'/'.join(events)}, got {seen}") from None

    async def quiet(self, event: str, seconds: float = 1.0) -> None:
        try:
            await self.until(event, seconds=seconds)
        except AssertionError:
            return
        raise AssertionError(f"{event} was delivered")

    async def send(self, event: str, data: object, channel: str | None = None) -> None:
        message = {"event": event, "data": data}
        if channel:
            message["channel"] = channel
        await self.socket.send(json.dumps(message))

    async def subscribe(self, channel: str, user: str | None = None, auth: str = "") -> Event:
        data: dict[str, Any] = {"channel": channel}
        if channel.startswith(("private-", "presence-")):
            custom = None
            if channel.startswith("presence-"):
                custom = {"user_id": user, "user_info": {"name": user}}
            signed_data = server.authenticate(
                channel=channel, socket_id=self.id, custom_data=custom
            )
            data.update(signed_data)
            self.shared = data.pop("shared_secret", "")
        if auth:
            data["auth"] = auth
        await self.send("pusher:subscribe", data)
        return await self.until(
            "pusher_internal:subscription_succeeded", "pusher:subscription_error", "pusher:error"
        )


async def subscribed(client: Client, channel: str, user: str | None = None) -> Event:
    reply = await client.subscribe(channel, user)
    assert reply["event"] == "pusher_internal:subscription_succeeded", reply
    return reply


def signed(
    method: str,
    path: str,
    body: object = None,
    params: dict[str, str] | None = None,
    secret: str = SECRET,
    stamp: int | None = None,
    md5: str | None = None,
) -> httpx.Response:
    """The signature exactly as the REST API page says, so no SDK checks a limit for us."""
    query = dict(
        params or {},
        auth_key=KEY,
        auth_timestamp=str(stamp or int(time.time())),
        auth_version="1.0",
    )
    raw = b"" if body is None else json.dumps(body).encode()
    if raw:
        query["body_md5"] = md5 or hashlib.md5(raw).hexdigest()
    path = f"/apps/{APP}{path}"
    text = "\n".join([method, path, "&".join(f"{k}={query[k]}" for k in sorted(query))])
    query["auth_signature"] = hmac.new(secret.encode(), text.encode(), hashlib.sha256).hexdigest()
    return httpx.request(
        method,
        f"{HTTP}{path}?{urlencode(query)}",
        content=raw or None,
        headers={"Content-Type": "application/json"},
        timeout=10,
    )


def outcome(response: httpx.Response) -> str:
    """Status, plus the error code in the body when a server refuses but still answers 200."""
    if response.status_code < 400 and '"error"' in response.text:
        return f"{response.status_code} with error body {response.json().get('code')}"
    return str(response.status_code)


async def connecting() -> str:
    async with Client() as a:
        assert a.id and a.timeout, "no socket_id or activity_timeout"
        await a.send("pusher:ping", {})
        await a.until("pusher:pong")
        return f"activity_timeout {a.timeout}"


async def bad_app_key() -> str:
    async with websockets.connect(WS.replace(KEY, "nope"), open_timeout=5) as socket:
        try:
            message = json.loads(await asyncio.wait_for(socket.recv(), 3))
        except websockets.ConnectionClosed as closed:
            assert closed.rcvd and closed.rcvd.code == 4001, f"closed {closed.rcvd}"
            return "close 4001"
        data = message["data"]
        data = data if isinstance(data, dict) else json.loads(data)
        assert message["event"] == "pusher:error" and data["code"] == 4001, message
        return "pusher:error 4001"


async def public() -> None:
    async with Client() as a, Client() as b:
        await subscribed(a, "room")
        await subscribed(b, "room")
        server.trigger("room", "news", {"n": 1})
        assert (await a.until("news"))["data"] == {"n": 1}
        await b.until("news")
        server.trigger("room", "skip", {}, socket_id=a.id)
        await b.until("skip")
        await a.quiet("skip")
        await a.send("pusher:unsubscribe", {"channel": "room"})
        await asyncio.sleep(0.2)
        server.trigger("room", "after", {})
        await a.quiet("after")


async def private() -> str:
    async with Client() as a:
        await subscribed(a, "private-a")
        server.trigger("private-a", "news", {"ok": 1})
        await a.until("news")
    async with Client() as b:
        reply = await b.subscribe("private-b", auth=f"{KEY}:{'0' * 64}")
        assert reply["event"] != "pusher_internal:subscription_succeeded", "bad signature accepted"
        server.trigger("private-b", "news", {})
        await b.quiet("news")
        return f"refused with {reply['event']}"


async def presence() -> None:
    channel = f"presence-{RUN}"
    async with Client() as a:
        data = (await subscribed(a, channel, "ann"))["data"]["presence"]
        assert data["count"] == 1 and data["ids"] == ["ann"], data
        assert data["hash"]["ann"] == {"name": "ann"}, data
        async with Client() as b:
            await subscribed(b, channel, "bob")
            assert (await a.until("pusher_internal:member_added"))["data"]["user_id"] == "bob"
            async with Client() as again:
                data = (await subscribed(again, channel, "bob"))["data"]["presence"]
                assert data["count"] == 2, f"same user counted twice: {data['count']}"
                await a.quiet("pusher_internal:member_added")
            await a.quiet("pusher_internal:member_removed")
        assert (await a.until("pusher_internal:member_removed"))["data"]["user_id"] == "bob"


async def encrypted() -> None:
    channel = f"private-encrypted-{RUN}"
    async with Client() as a:
        await subscribed(a, channel)
        server.trigger(channel, "secret", {"card": "4111"})
        data = (await a.until("secret"))["data"]
        assert set(data) == {"nonce", "ciphertext"}, data
        box = nacl.secret.SecretBox(base64.b64decode(a.shared))
        plain = box.decrypt(base64.b64decode(data["ciphertext"]), base64.b64decode(data["nonce"]))
        assert json.loads(plain) == {"card": "4111"}


async def leaked(listener: Client, event: str) -> bool:
    try:
        while True:
            if (await listener.next(0.8))["event"] == event:
                return True
    except TimeoutError:
        return False


async def client_events() -> None:
    """Fresh connections per case, so one case's error frame cannot fail the next."""
    wrong: list[str] = []
    async with Client() as a, Client() as b:
        await subscribed(a, "private-chat")
        await subscribed(b, "private-chat")
        await a.send("client-typing", {"who": "a"}, "private-chat")
        assert (await b.until("client-typing"))["data"] == {"who": "a"}
        if await leaked(a, "client-typing"):
            wrong.append("echoed to sender")
    async with Client() as b, Client() as outsider:
        await subscribed(b, "private-chat")
        await outsider.send("client-typing", {}, "private-chat")
        if await leaked(b, "client-typing"):
            wrong.append("accepted from a socket not subscribed")
    async with Client() as a, Client() as b:
        await subscribed(a, "open")
        await subscribed(b, "open")
        await a.send("client-typing", {}, "open")
        if await leaked(b, "client-typing"):
            wrong.append("accepted on a public channel")
    async with Client() as a, Client() as b:
        await subscribed(a, f"presence-ce-{RUN}", "ann")
        await subscribed(b, f"presence-ce-{RUN}", "bob")
        await a.send("client-wave", {}, f"presence-ce-{RUN}")
        message = await b.until("client-wave")
        if message.get("user_id") != "ann":
            wrong.append("no user_id on presence event")
    assert not wrong, ", ".join(wrong)


async def client_event_rate() -> str:
    async with Client() as a, Client() as b:
        await subscribed(a, "private-rate")
        await subscribed(b, "private-rate")
        for i in range(60):
            await a.send("client-spam", {"i": i}, "private-rate")
        got = 0
        try:
            while True:
                got += (await b.next(1.5))["event"] == "client-spam"
        except TimeoutError:
            pass
        assert got < 60, "60 of 60 delivered at once; hosted limit is 10 per second"
        return f"{got} of 60 delivered"


async def multi_and_batch() -> None:
    async with Client() as a:
        for channel in ("m1", "m2", "b1", "b2"):
            await subscribed(a, channel)
        server.trigger(["m1", "m2"], "multi", {})
        got = {(await a.until("multi"))["channel"], (await a.until("multi"))["channel"]}
        assert got == {"m1", "m2"}
        server.trigger_batch(
            [
                {"channel": "b1", "name": "batch", "data": "1"},
                {"channel": "b2", "name": "batch", "data": "2"},
            ]
        )
        got = {(await a.until("batch"))["channel"], (await a.until("batch"))["channel"]}
        assert got == {"b1", "b2"}


def limits() -> str:
    one = {"name": "e", "channel": "limits", "data": "x"}
    cases = {
        "batch of 11": signed("POST", "/batch_events", {"batch": [one] * 11}),
        "data over 10KB": signed(
            "POST", "/events", {"name": "e", "channels": ["limits"], "data": "x" * 10241}
        ),
        "101 channels": signed(
            "POST",
            "/events",
            {"name": "e", "channels": [f"c{i}" for i in range(101)], "data": "x"},
        ),
        "name of 201": signed(
            "POST", "/events", {"name": "n" * 201, "channels": ["limits"], "data": "x"}
        ),
        "channel of 201": signed(
            "POST", "/events", {"name": "e", "channels": ["c" * 201], "data": "x"}
        ),
        "bad channel chars": signed(
            "POST", "/events", {"name": "e", "channels": ["a b#"], "data": "x"}
        ),
    }
    ok = signed("POST", "/batch_events", {"batch": [one] * 10})
    assert ok.status_code == 200, f"batch of 10: {ok.status_code} {ok.text[:80]}"
    accepted = [label for label, response in cases.items() if outcome(response) == "200"]
    codes = ", ".join(f"{label}={outcome(response)}" for label, response in cases.items())
    refused = all(r.status_code >= 400 for r in cases.values())
    assert not accepted and refused, f"accepted {accepted}; {codes}"
    return codes


def refused_signatures() -> str:
    body = {"name": "e", "channels": ["x"], "data": "x"}
    cases = {
        "wrong secret": signed("POST", "/events", body, secret="nope"),
        "old timestamp": signed("POST", "/events", body, stamp=int(time.time()) - 900),
        "wrong body_md5": signed("POST", "/events", body, md5="0" * 32),
        "read wrong secret": signed("GET", "/channels", secret="nope"),
    }
    codes = ", ".join(f"{label}={outcome(response)}" for label, response in cases.items())
    assert all(response.status_code in (401, 403) for response in cases.values()), codes
    return codes


async def channel_queries() -> None:
    room, members = f"q-{RUN}", f"presence-q-{RUN}"

    def get(path: str, **params: str) -> Any:  # noqa: ANN401  (any JSON)
        response = signed("GET", path, params=params)
        assert response.status_code == 200, f"{path} {response.status_code} {response.text[:90]}"
        return response.json()

    async with Client() as a, Client() as b:
        await subscribed(a, room)
        await subscribed(b, room)
        await subscribed(a, members, "ann")
        await subscribed(b, members, "bob")
        listed = get("/channels", filter_by_prefix="presence-q-", info="user_count")["channels"]
        assert listed == {members: {"user_count": 2}}, listed
        assert room in get("/channels")["channels"]
        info = get(f"/channels/{room}", info="subscription_count")
        assert info["occupied"] and info.get("subscription_count") == 2, info
        users = sorted(user["id"] for user in get(f"/channels/{members}/users")["users"])
        assert users == ["ann", "bob"], users
        assert get("/channels/never-used")["occupied"] is False


async def sdk_reads() -> None:
    """The same reads through the official server SDK, unchanged."""
    async with Client() as a:
        await subscribed(a, f"presence-sdk-{RUN}", "ann")
        server.channels_info()
        server.channels_info(prefix_filter="presence-", attributes=["user_count"])
        server.channel_info(f"presence-sdk-{RUN}", attributes=["user_count"])
        server.users_info(f"presence-sdk-{RUN}")


async def our_interface() -> None:
    """What app/platforms/realtime/pusher.py does, against the same server."""
    async with httpx.AsyncClient(timeout=10) as http, Client() as a, Client() as b:
        live = connect(http)
        assert isinstance(live, Pusher)
        own, room = live.user_channel(f"own-{RUN}"), f"presence-ours-{RUN}"
        await a.send("pusher:subscribe", {"channel": own, **live.sign(a.id, own)})
        await a.until("pusher_internal:subscription_succeeded")
        await live.publish(own, "changed", {"kind": "files", "id": "1"})
        assert (await a.until("changed"))["data"] == {"kind": "files", "id": "1"}
        await live.publish_many([Message(own, "many", {"n": str(n)}) for n in range(12)])
        got = [(await a.until("many"))["data"]["n"] for _ in range(12)]
        assert sorted(got, key=int) == [str(n) for n in range(12)], got
        member = Member("ann", {"name": "Ann"})
        await b.send("pusher:subscribe", {"channel": room, **live.sign(b.id, room, member)})
        await b.until("pusher_internal:subscription_succeeded")
        assert (await live.state(room)).users == 1
        assert (await live.state(own)).occupied
        assert not (await live.state(f"never-{RUN}")).occupied


async def publish_info() -> None:
    async with Client() as a:
        await subscribed(a, "pinfo")
        response = signed(
            "POST",
            "/events",
            {"name": "e", "channels": ["pinfo"], "data": "x", "info": "subscription_count"},
        )
        found = response.json().get("channels", {}).get("pinfo", {})
        assert found.get("subscription_count") == 1, response.text[:100]


async def cache_channel() -> None:
    channel = f"cache-{RUN}"
    async with Client() as a:
        await subscribed(a, channel)
        await a.until("pusher:cache_miss", seconds=2)
    server.trigger(channel, "state", {"v": 7})
    async with Client() as b:
        await subscribed(b, channel)
        assert (await b.until("state"))["data"] == {"v": 7}


async def signin(client: Client, user: str) -> None:
    signed_user = server.authenticate_user(client.id, {"id": user, "name": "Ann"})
    await client.send("pusher:signin", signed_user)
    await client.until("pusher:signin_success")
    await client.send("pusher:subscribe", {"channel": f"#server-to-user-{user}"})
    await client.until("pusher_internal:subscription_succeeded")


async def send_to_user() -> None:
    async with Client() as a:
        await signin(a, f"u-{RUN}")
        server.send_to_user(f"u-{RUN}", "direct", {"hi": 1})
        await a.until("direct")


async def terminate_user() -> str:
    """Signed by hand: pusher-python 3.3.4 posts this one without the /apps/{id} prefix."""
    async with Client() as a:
        await signin(a, f"t-{RUN}")
        response = signed("POST", f"/users/t-{RUN}/terminate_connections", {})
        assert response.status_code == 200, f"{response.status_code} {response.text[:80]}"
        try:
            while True:
                await a.next(3)
        except websockets.ConnectionClosed as closed:
            return f"closed {closed.rcvd.code if closed.rcvd else 'without a code'}"
        except TimeoutError:
            raise AssertionError("connection stayed open after terminate") from None


async def webhooks() -> str:
    if not HOOK:
        raise NotRun("REALTIME_CHECK_HOOK is not set")
    channel, members = f"private-hook-{RUN}", f"presence-hook-{RUN}"
    hooks.clear()
    async with Client() as a:
        await subscribed(a, channel)
        await subscribed(a, members, "ann")
        await a.send("client-ping", {"n": 1}, channel)
        await asyncio.sleep(1)
    wanted = {
        ("channel_occupied", channel),
        ("channel_vacated", channel),
        ("client_event", channel),
        ("member_added", members),
        ("member_removed", members),
    }
    end = time.time() + 8
    got: set[tuple[str, str]] = set()
    while not wanted <= got and time.time() < end:
        await asyncio.sleep(0.2)
        got = {(h["name"], h["channel"]) for h in hooks}
    assert hooks, "no webhook arrived"
    missing = sorted(name for name, _ in wanted - got)
    assert not missing, f"missing {missing}"
    assert all(h["signed"] for h in hooks), "bad webhook signature"
    return f"{len(hooks)} events, signatures good"


async def many_connections() -> str:
    _, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
    resource.setrlimit(resource.RLIMIT_NOFILE, (hard, hard))
    gate = asyncio.Semaphore(100)
    clients: list[Client] = []

    async def open_one() -> None:
        async with gate:
            client = Client()
            await client.__aenter__()
            await subscribed(client, f"crowd-{RUN}")
            clients.append(client)

    start = time.time()
    results = await asyncio.gather(
        *(open_one() for _ in range(CONNECTIONS)), return_exceptions=True
    )
    failed = [r for r in results if isinstance(r, BaseException)]
    opened = time.time() - start
    if CONTAINER:
        stats = await asyncio.create_subprocess_exec(
            *("docker", "stats", "--no-stream", "--format", "{{.MemUsage}}", CONTAINER),
            stdout=asyncio.subprocess.PIPE,
        )
        out, _ = await asyncio.wait_for(stats.communicate(), 60)
        assert stats.returncode == 0, "docker stats failed"
        measured["memory"] = out.decode().strip()
    start = time.time()
    server.trigger(f"crowd-{RUN}", "all", {})
    got = await asyncio.gather(
        *(c.until("all", seconds=20) for c in clients), return_exceptions=True
    )
    fanout = time.time() - start
    delivered = sum(isinstance(m, dict) for m in got)
    for client in clients:
        client.socket.transport.abort()
    assert not failed and delivered == CONNECTIONS, (
        f"{len(clients)} connected, {len(failed)} failed ({failed[:1]}), {delivered} got the event"
    )
    return f"{delivered} connections in {opened:.1f}s, fan-out {fanout:.2f}s"


def memory() -> str:
    if "memory" not in measured:
        raise NotRun("REALTIME_CHECK_CONTAINER is not set")
    return f"{measured['memory']} with {CONNECTIONS} connections"


async def restart() -> str:
    if not RESTART:
        raise NotRun("REALTIME_CHECK_RESTART is not set")
    channel = f"cache-again-{RUN}"
    async with Client() as a:
        await subscribed(a, channel)
        server.trigger(channel, "state", {"v": 1})
        await a.until("state")
        process = await asyncio.create_subprocess_exec(
            *shlex.split(RESTART), stdout=asyncio.subprocess.DEVNULL
        )
        code = None
        try:
            while True:
                await a.next(25)
        except websockets.ConnectionClosed as closed:
            code = closed.rcvd.code if closed.rcvd else None
        assert await process.wait() == 0, "the restart command failed"
    wait_for_server()
    async with Client() as b:
        await subscribed(b, channel)
        kept = (await b.until("state", "pusher:cache_miss"))["event"] == "state"
        server.trigger(channel, "again", {})
        await b.until("again")
    return f"old socket closed with {code}; cached event kept over restart: {kept}"


def wait_for_server(seconds: float = 40) -> None:
    end = time.time() + seconds
    while True:
        try:
            signed("GET", "/channels").raise_for_status()
            return
        except httpx.HTTPError:
            if time.time() > end:
                raise
            time.sleep(0.25)


CHECKS: list[Callable[[], object] | Callable[[], Coroutine[Any, Any, object]]] = [
    connecting,
    bad_app_key,
    public,
    private,
    presence,
    encrypted,
    client_events,
    client_event_rate,
    multi_and_batch,
    limits,
    refused_signatures,
    channel_queries,
    publish_info,
    cache_channel,
    sdk_reads,
    our_interface,
    send_to_user,
    terminate_user,
    webhooks,
    many_connections,
    memory,
    restart,
]


def main() -> int:
    receiver = None
    if HOOK:
        host, _, port = HOOK.rpartition(":")
        receiver = ThreadingHTTPServer((host, int(port)), Hook)
        threading.Thread(target=receiver.serve_forever, daemon=True).start()
    wait_for_server()
    count = {"PASS": 0, "FAIL": 0, "NOTRUN": 0}
    for check in CHECKS:
        started = time.time()
        try:
            result = check()
            detail = asyncio.run(result) if isinstance(result, Coroutine) else result
            status = "PASS"
        except NotRun as error:
            status, detail = "NOTRUN", str(error)
        except AssertionError as error:
            line = traceback.extract_tb(error.__traceback__)[-1].lineno
            status, detail = "FAIL", f"{error} (line {line})"
        except Exception as error:  # Any failure is one check's result, not the end of the run.
            status, detail = "FAIL", f"{type(error).__name__}: {error}"
        count[status] += 1
        took = time.time() - started
        print(f"{status:6} {check.__name__:20} {took:5.1f}s {str(detail or '')[:300]}", flush=True)
    print(count)
    if receiver:
        receiver.shutdown()
    return 1 if count["FAIL"] else 0


if __name__ == "__main__":
    sys.exit(main())
