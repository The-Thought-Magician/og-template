import { act, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { listen } from "@/lib/live";
import { json, serve } from "./server";
import { Fake, useFakeSockets } from "./sockets";

const change = { kind: "files", id: "x1" };
const stops: (() => void)[] = [];

beforeEach(useFakeSockets);
afterEach(() => {
  for (const stop of stops.splice(0)) stop();
  vi.useRealTimers();
});

/** Listens with one grant, and keeps what the page would be told. */
function start(grant: Record<string, string>, routes: Parameters<typeof serve>[0] = {}) {
  const calls = serve({ "GET /api/realtime": () => json(grant), ...routes });
  const heard = { ready: vi.fn(), change: vi.fn() };
  stops.push(listen(heard));
  const asked = () => calls.filter((call) => call.route === "GET /api/realtime").length;
  return { ...heard, calls, asked };
}

async function opened(count = 1) {
  await waitFor(() => expect(Fake.all).toHaveLength(count));
  return Fake.all[count - 1];
}

/** Fake time, then enough of it for any first retry. */
const later = () => act(() => vi.advanceTimersByTimeAsync(2000));

const ably = { client: "ably", url: "https://ably.test/event-stream", channel: "private:user-u1", token: "a.b.c" };

test("Ably reads one channel and asks for a new token after an error", async () => {
  const heard = start(ably);
  const source = await opened();
  expect(source.url).toBe("https://ably.test/event-stream?v=1.2&channels=private%3Auser-u1&accessToken=a.b.c");
  await source.opens();
  expect(heard.ready).toHaveBeenCalledOnce();
  await source.says({ name: "changed", data: JSON.stringify(change) });
  await source.says({ name: "other", data: "{}" });
  expect(heard.change.mock.calls).toEqual([[change]]);
  vi.useFakeTimers();
  await source.fails();
  expect(source.closed).toBe(true);
  await later();
  expect(heard.asked()).toBe(2);
});

const azure = { client: "azure", url: "wss://azure.test/client/hubs/app?access_token=t", channel: "user-u1" };

test("Azure hears what is sent to its user and reconnects when closed", async () => {
  const heard = start(azure);
  const socket = await opened();
  expect(socket.url).toBe(azure.url);
  await socket.opens();
  expect(heard.ready).toHaveBeenCalledOnce();
  await socket.says({ event: "changed", data: change });
  await socket.says({ event: "other", data: {} });
  expect(heard.change.mock.calls).toEqual([[change]]);
  vi.useFakeTimers();
  await socket.drops();
  await later();
  expect(heard.asked()).toBe(2);
});

const centrifugo = { client: "centrifugo", url: "ws://cent.test/connection/websocket", channel: "user-u1", token: "a.b.c" };
const connected = { id: 1, connect: { ping: 25, pong: true } };
const push = (event: string, data: object) =>
  JSON.stringify({ push: { channel: centrifugo.channel, pub: { data: { event, data } } } });

test("Centrifugo connects with its token, answers pings and reads pushes", async () => {
  const heard = start(centrifugo);
  const socket = await opened();
  expect(socket.url).toBe(centrifugo.url);
  await socket.opens();
  expect(socket.sent).toEqual([{ id: 1, connect: { token: "a.b.c" } }]);
  await socket.says(connected);
  expect(heard.ready).toHaveBeenCalledOnce();
  await socket.says("{}");
  expect(socket.sent[1]).toEqual({});
  // One message may hold several replies, a line each.
  await socket.says(`${push("changed", change)}\n${push("other", {})}`);
  await socket.says({ push: { channel: centrifugo.channel, subscribe: {} } });
  expect(heard.change.mock.calls).toEqual([[change]]);
});

test("Centrifugo gives up a connection that goes silent or is refused", async () => {
  vi.useFakeTimers({ shouldAdvanceTime: true });
  const heard = start(centrifugo);
  const socket = await opened();
  await socket.opens();
  await socket.says(connected);
  await act(() => vi.advanceTimersByTimeAsync(36_000));
  expect(socket.closed).toBe(true);
  const second = await opened(2);
  await second.says({ id: 1, error: { code: 109 } });
  expect(second.closed).toBe(true);
  expect(heard.ready).toHaveBeenCalledOnce();
});

test.each([
  [3005, 2],
  [3001, 2],
  [3500, 1],
  [4501, 1],
])("Centrifugo close code %i leads to %i connections", async (code, connections) => {
  const heard = start(centrifugo);
  const socket = await opened();
  vi.useFakeTimers();
  await socket.drops(code);
  await later();
  expect(heard.asked()).toBe(connections);
});

const hub = "https://hub.test/.well-known/mercure?match=urn%3Auser%3Au1";
const mercure = { client: "mercure", url: hub, channel: "urn:user:u1", token: "a.b.c" };

function feed() {
  let controller!: ReadableStreamDefaultController<Uint8Array>;
  const body = new ReadableStream<Uint8Array>({ start: (given) => void (controller = given) });
  const write = (text: string) => act(async () => controller.enqueue(new TextEncoder().encode(text)));
  return { answer: () => new Response(body), write, end: () => act(async () => controller.close()) };
}

test("Mercure sends its token in a header and reads the stream", async () => {
  const stream = feed();
  // A body can be read once, so the second connection gets a stream of its own.
  const heard = start(mercure, { [`GET ${hub}`]: [stream.answer, feed().answer] });
  await waitFor(() => expect(heard.ready).toHaveBeenCalledOnce());
  const request = heard.calls.find((call) => call.route === `GET ${hub}`)!;
  expect(request.headers).toEqual({ authorization: "Bearer a.b.c" });
  const message = `data: ${JSON.stringify({ event: "changed", data: change })}`;
  await stream.write(":\n\nid: 1\n" + message.slice(0, 10));
  await stream.write(`${message.slice(10)}\n\ndata: {"event":"other"}\n\n`);
  await waitFor(() => expect(heard.change.mock.calls).toEqual([[change]]));
  vi.useFakeTimers();
  await stream.end();
  await later();
  expect(heard.asked()).toBe(2);
});

test("Mercure tries again after a refusal", async () => {
  vi.useFakeTimers({ shouldAdvanceTime: true });
  const heard = start(mercure, { [`GET ${hub}`]: () => json({}, 401) });
  await act(() => vi.advanceTimersByTimeAsync(2000));
  await waitFor(() => expect(heard.asked()).toBeGreaterThan(1));
  expect(heard.ready).not.toHaveBeenCalled();
});

test("leaving a page closes the Mercure stream without a retry", async () => {
  const stream = feed();
  const heard = start(mercure, { [`GET ${hub}`]: stream.answer });
  await waitFor(() => expect(heard.ready).toHaveBeenCalledOnce());
  vi.useFakeTimers();
  stops.pop()!();
  const request = heard.calls.find((call) => call.route === `GET ${hub}`)!;
  expect(request.signal!.aborted).toBe(true);
  await stream.end();
  await later();
  expect(heard.asked()).toBe(1);
});

test.each([azure, centrifugo])("leaving a page closes the $client socket without a retry", async (grant) => {
  const heard = start(grant);
  const socket = await opened();
  vi.useFakeTimers();
  stops.pop()!();
  expect(socket.closed).toBe(true);
  await socket.drops(1000);
  await later();
  expect(heard.asked()).toBe(1);
});
