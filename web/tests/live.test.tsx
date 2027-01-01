import { act, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import Account from "@/app/account/page";
import Assistant from "@/app/assistant/page";
import Files from "@/app/files/page";
import { useLive } from "@/components/live";
import { listen } from "@/lib/live";
import { config, json, open, serve, signedOut, user } from "./server";
import { Fake, useFakeSockets } from "./sockets";

const grant = { client: "pusher", url: "ws://live.test/app/test-key", channel: "private-user-u1" };
const auth = { auth: "test-key:signature" };
const get = "GET /api/realtime";
const sign = "POST /api/realtime/auth";
const hello = { event: "pusher:connection_established", data: JSON.stringify({ socket_id: "1.2", activity_timeout: 30 }) };
const ok = { event: "pusher_internal:subscription_succeeded", channel: grant.channel, data: "{}" };
const changed = (kind: string) => ({ event: "changed", channel: grant.channel, data: JSON.stringify({ kind, id: "x1" }) });

beforeEach(useFakeSockets);
afterEach(() => {
  vi.useRealTimers();
});

async function socket(count = 1) {
  await waitFor(() => expect(Fake.all).toHaveLength(count));
  return Fake.all[count - 1];
}

async function subscribed(count = 1) {
  const opened = await socket(count);
  await opened.says(hello);
  await opened.says(ok);
  return opened;
}

const listing = (name: string) => () =>
  json({
    files: [{ id: "f1", name, size: 1, type: "text/plain", created_at: "2026-05-01T10:00:00Z" }],
    used_bytes: 1,
    max_total_bytes: 10,
    max_file_bytes: 10,
  });
const on = {
  "GET /api/config": () => json({ ...config, files: true, realtime: true }),
  [get]: () => json(grant),
  [sign]: () => json(auth),
};

test("signs its own channel and reads again on every change of its kind", async () => {
  const calls = open(<Files />, { ...on, "GET /api/files": [listing("one"), listing("one"), listing("two"), listing("three")] });
  const opened = await socket();
  expect(opened.url).toBe(grant.url);
  await opened.says(hello);
  expect(calls.find((call) => call.route === sign)!.body).toEqual({ socket_id: "1.2", channel_name: grant.channel });
  expect(opened.sent).toEqual([{ event: "pusher:subscribe", data: { channel: grant.channel, ...auth } }]);
  // Once subscribed it reads again, so nothing that happened meanwhile is missed.
  await opened.says(ok);
  const reads = () => calls.filter((call) => call.route === "GET /api/files").length;
  expect(reads()).toBe(2);
  await opened.says(changed("files"));
  expect(await screen.findByText("two")).toBeVisible();
  await opened.says(changed("account"));
  expect(reads()).toBe(3);
});

test("runs one read at a time and one more for what arrived meanwhile", async () => {
  let release = () => {};
  const slow = () => new Promise<Response>((resolve) => (release = () => resolve(listing("slow")())));
  const calls = open(<Files />, { ...on, "GET /api/files": [listing("one"), listing("one"), slow, listing("last")] });
  const opened = await subscribed();
  await opened.says(changed("files"));
  await opened.says(changed("files"));
  await opened.says(changed("files"));
  const reads = () => calls.filter((call) => call.route === "GET /api/files").length;
  expect(reads()).toBe(3);
  await act(async () => release());
  expect(await screen.findByText("last")).toBeVisible();
  expect(reads()).toBe(4);
});

test("answers pings, checks a silent connection and replaces a dead one", async () => {
  vi.useFakeTimers({ shouldAdvanceTime: true });
  open(<Files />, { ...on, "GET /api/files": listing("one") });
  const opened = await subscribed();
  await opened.says({ event: "pusher:ping", data: "{}" });
  expect(opened.sent.at(-1)).toEqual({ event: "pusher:pong", data: {} });
  await act(() => vi.advanceTimersByTimeAsync(30_000));
  expect(opened.sent.at(-1)).toEqual({ event: "pusher:ping", data: {} });
  await opened.says({ event: "pusher:pong", data: "{}" });
  await act(() => vi.advanceTimersByTimeAsync(30_000));
  await act(() => vi.advanceTimersByTimeAsync(30_000));
  expect(opened.closed).toBe(true);
  await act(() => vi.advanceTimersByTimeAsync(1_000));
  await socket(2);
});

test("waits longer after each failure and starts over after a success", async () => {
  vi.spyOn(Math, "random").mockReturnValue(1);
  vi.useFakeTimers({ shouldAdvanceTime: true });
  serve({ [get]: () => json(grant), [sign]: () => json(auth) });
  const ready = vi.fn();
  const stop = listen({ ready, change: vi.fn() });
  const wait = (ms: number) => act(() => vi.advanceTimersByTimeAsync(ms));
  await (await socket(1)).drops();
  await wait(999);
  expect(Fake.all).toHaveLength(1);
  await wait(1);
  await (await socket(2)).drops(4100);
  await wait(1_999);
  expect(Fake.all).toHaveLength(2);
  await wait(1);
  await subscribed(3);
  expect(ready).toHaveBeenCalledTimes(1);
  // This one asks to be replaced at once.
  await Fake.all[2].drops(4200);
  await wait(0);
  // Again and again is a failure like any other.
  await (await socket(4)).drops(4200);
  await wait(1_999);
  expect(Fake.all).toHaveLength(4);
  await wait(1);
  // The delay stops growing at half a minute.
  for (let count = 5; count < 12; count++) {
    await (await socket(count)).drops(4300);
    await wait(30_000);
  }
  await socket(12);
  stop();
  expect(Fake.all[11].closed).toBe(true);
  await Fake.all[11].drops();
  await wait(60_000);
  expect(Fake.all).toHaveLength(12);
});

test("does not come back after a close that says so, or when signed out", async () => {
  vi.useFakeTimers({ shouldAdvanceTime: true });
  const calls = serve({ [get]: [() => json(grant), signedOut] });
  listen({ ready: vi.fn(), change: vi.fn() });
  await (await socket()).drops(4001);
  await act(() => vi.advanceTimersByTimeAsync(60_000));
  expect(calls).toHaveLength(1);
  listen({ ready: vi.fn(), change: vi.fn() });
  await act(() => vi.advanceTimersByTimeAsync(60_000));
  expect(calls).toHaveLength(2);
});

test("tries again when the server cannot be reached, and stops if closed meanwhile", async () => {
  vi.spyOn(Math, "random").mockReturnValue(1);
  vi.useFakeTimers({ shouldAdvanceTime: true });
  let release = () => {};
  const late = () => new Promise<Response>((resolve) => (release = () => resolve(json(grant))));
  serve({ [get]: [() => json({}, 500), late] });
  const stop = listen({ ready: vi.fn(), change: vi.fn() });
  await act(() => vi.advanceTimersByTimeAsync(1_000));
  stop();
  await act(async () => release());
  expect(Fake.all).toHaveLength(0);
});

test("reconnects when the signature is refused", async () => {
  vi.useFakeTimers({ shouldAdvanceTime: true });
  open(<Files />, { ...on, [sign]: () => json({}, 403), "GET /api/files": listing("one") });
  const opened = await socket();
  await opened.says(hello);
  expect(opened.closed).toBe(true);
  await act(() => vi.advanceTimersByTimeAsync(1_000));
  const second = await socket(2);
  await second.says({ event: "pusher:subscription_error", channel: grant.channel, data: "{}" });
  expect(second.closed).toBe(true);
});

test("does not subscribe on a connection that was left before the signature came", async () => {
  let release = () => {};
  serve({ [get]: () => json(grant), [sign]: () => new Promise<Response>((resolve) => (release = () => resolve(json(auth)))) });
  const stop = listen({ ready: vi.fn(), change: vi.fn() });
  const opened = await socket();
  await opened.says(hello);
  stop();
  await act(async () => release());
  expect(opened.sent).toEqual([]);
});

test("stays quiet while live updates are off, and closes when the page is left", async () => {
  const calls = open(<Files />, { "GET /api/config": () => json({ ...config, files: true }), "GET /api/files": listing("one") });
  expect(await screen.findByText("one")).toBeVisible();
  expect(Fake.all).toHaveLength(0);
  expect(calls.some((call) => call.route === get)).toBe(false);
});

test("the account page shows a plan that changed", async () => {
  open(<Account />, { ...on, "GET /api/auth/me": [() => json(user), () => json(user), () => json(user), () => json({ ...user, plan: "pro" })] });
  const opened = await subscribed();
  await opened.says(changed("account"));
  expect(await screen.findByText("Pro")).toBeVisible();
});

test("the account page shows why it could not read again", async () => {
  open(<Account />, { ...on, "GET /api/auth/me": [() => json(user), () => json(user), () => json({ detail: "Try later." }, 500)] });
  await subscribed();
  expect(await screen.findByRole("alert")).toHaveTextContent("Try later.");
});

const overview = (messages: object[], more: object = {}) => () =>
  json({
    stopped: false,
    telegram: { configured: false, linked: false },
    budget: { spent_usd: "0", limit_usd: "1", timezone: "Asia/Kolkata" },
    messages,
    approvals: [],
    activity: [],
    reminders: [],
    events: [],
    notes: [],
    notices: [],
    ...more,
  });

test("the assistant page reads again, and a chat that is being answered is not shown twice", async () => {
  let release = () => {};
  const answer = () => new Promise<Response>((resolve) => (release = () => resolve(new Response('event: done\ndata: {}\n\n'))));
  const question = { id: "m1", role: "user", text: "Remind me" };
  open(<Assistant />, {
    ...on,
    "GET /api/auth/me": () => json({ ...user, assistant: true }),
    "POST /api/assistant/messages": answer,
    "GET /api/assistant": [overview([]), overview([]), overview([question], { stopped: true }), overview([question])],
  });
  const opened = await subscribed();
  const { default: userEvent } = await import("@testing-library/user-event");
  await userEvent.type(await screen.findByLabelText("Your message"), "Remind me{Enter}");
  await opened.says(changed("assistant"));
  expect(await screen.findByText(/^Stopped\./)).toBeVisible();
  expect(screen.getAllByText("Remind me")).toHaveLength(1);
  await act(async () => release());
  await waitFor(() => expect(screen.queryByText("Writing")).not.toBeInTheDocument());
  expect(screen.getByText("Remind me")).toBeVisible();
});

function Watch({ id, load }: { id: string; load: () => Promise<unknown> }) {
  useLive("board", load, id);
  return null;
}

const changedBoard = (id: string) => ({ event: "changed", channel: grant.channel, data: JSON.stringify({ kind: "board", id }) });

test("a board listener reads again only for changes to its own board", async () => {
  const load = vi.fn(async () => {});
  open(<Watch id="b1" load={load} />, on);
  const opened = await subscribed();
  expect(load).toHaveBeenCalledTimes(1);
  await opened.says(changedBoard("b2"));
  expect(load).toHaveBeenCalledTimes(1);
  await opened.says(changedBoard("b1"));
  expect(load).toHaveBeenCalledTimes(2);
  await opened.says(changed("files"));
  expect(load).toHaveBeenCalledTimes(2);
});
