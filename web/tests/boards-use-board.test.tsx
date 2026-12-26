import { act, renderHook, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, expect, test } from "vitest";
import type { ReactNode } from "react";
import { useBoard } from "@/components/boards/use-board";
import { SessionProvider } from "@/components/session";
import { api, type Board, type CardSummary } from "@/lib/api";
import { config, json, serve, user } from "./server";
import { Fake, useFakeSockets } from "./sockets";

const read = "GET /api/boards/b1";
const move = (card: string) => `POST /api/cards/${card}/move`;
const grant = { client: "pusher", url: "ws://live.test/app/test-key", channel: "private-user-u1" };
const auth = { auth: "test-key:signature" };
const hello = { event: "pusher:connection_established", data: JSON.stringify({ socket_id: "1.2", activity_timeout: 30 }) };
const ok = { event: "pusher_internal:subscription_succeeded", channel: grant.channel, data: "{}" };
const changed = (kind: string, id: string) => ({ event: "changed", channel: grant.channel, data: JSON.stringify({ kind, id }) });

beforeEach(() => {
  useFakeSockets();
  Object.defineProperty(document, "visibilityState", { configurable: true, get: () => "visible" });
});
afterEach(() => {
  Reflect.deleteProperty(document, "visibilityState");
});

const card = (id: string, list_id: string): CardSummary => ({
  id,
  list_id,
  title: id,
  due_at: null,
  due_done: false,
  label_ids: [],
  people_ids: [],
  checklist: { done: 0, total: 0 },
  comment_count: 0,
  file_count: 0,
  has_description: false,
});

const board = (title: string, cards = [card("a", "l1"), card("b", "l1"), card("c", "l2")], id = "b1"): Board => ({
  id,
  title,
  colour: "blue",
  archived: false,
  template: false,
  shared: false,
  team_id: "t1",
  role: "member",
  lists: [
    { id: "l1", title: "To do" },
    { id: "l2", title: "Doing" },
  ],
  labels: [],
  people: [],
  cards,
});

/** An answer the test releases by hand, when it chooses. */
function held() {
  let send!: (response: Response) => void;
  const pending = new Promise<Response>((resolve) => {
    send = resolve;
  });
  return { answer: () => pending, send };
}

function Wrapper({ children }: { children: ReactNode }) {
  return <SessionProvider>{children}</SessionProvider>;
}

type Routes = Parameters<typeof serve>[0];

function mount(routes: Routes = {}, id = "b1") {
  const calls = serve({ "GET /api/config": () => json(config), "GET /api/auth/me": () => json(user), ...routes });
  const hook = renderHook(({ id }: { id: string }) => useBoard(id), { initialProps: { id }, wrapper: Wrapper });
  return { calls, ...hook };
}

type Calls = ReturnType<typeof serve>;
const count = (calls: Calls, route: string) => calls.filter((call) => call.route === route).length;
const shown = () => act(() => {
  document.dispatchEvent(new Event("visibilitychange"));
});
/** Lets the answers that were released reach the page. */
const settle = () =>
  act(
    () =>
      new Promise<void>((resolve) => {
        setTimeout(resolve, 10);
      }),
  );
const order = (value: { board: Board | null }) => value.board!.cards.map((item) => item.id);
const listOf = (value: { board: Board | null }, id: string) => value.board!.cards.find((item) => item.id === id)!.list_id;

test("loads the board and counts each reading in the version", async () => {
  const { result, calls } = mount({ [read]: () => json(board("Plan")) });
  await waitFor(() => expect(result.current.board?.title).toBe("Plan"));
  expect(result.current.version).toBe(1);
  shown();
  await waitFor(() => expect(result.current.version).toBe(2));
  expect(count(calls, read)).toBe(2);
});

test("reads again when the page is shown again, and not while it is hidden", async () => {
  const { result, calls } = mount({ [read]: () => json(board("Plan")) });
  await waitFor(() => expect(result.current.version).toBe(1));
  Object.defineProperty(document, "visibilityState", { configurable: true, get: () => "hidden" });
  shown();
  expect(count(calls, read)).toBe(1);
  Object.defineProperty(document, "visibilityState", { configurable: true, get: () => "visible" });
  shown();
  await waitFor(() => expect(result.current.version).toBe(2));
});

test("reads again on a live change of this board, and not of another", async () => {
  const { result, calls } = mount({
    "GET /api/config": () => json({ ...config, realtime: true }),
    "GET /api/realtime": () => json(grant),
    "POST /api/realtime/auth": () => json(auth),
    [read]: () => json(board("Plan")),
  });
  await waitFor(() => expect(Fake.all).toHaveLength(1));
  const socket = Fake.all[0];
  await socket.says(hello);
  await socket.says(ok);
  await waitFor(() => expect(result.current.version).toBe(2));
  await socket.says(changed("board", "b2"));
  await socket.says(changed("files", "b1"));
  expect(count(calls, read)).toBe(2);
  await socket.says(changed("board", "b1"));
  await waitFor(() => expect(count(calls, read)).toBe(3));
});

test("says the board is missing when it is not there", async () => {
  const { result } = mount({ [read]: () => json({ detail: "Not found." }, 404) });
  await waitFor(() => expect(result.current.missing).toBe(true));
  expect(result.current.board).toBeNull();
});

test("says when a reading fails, and a good reading clears that", async () => {
  const { result } = mount({ [read]: [() => json({ detail: "Try again later." }, 500), () => json(board("Plan"))] });
  await waitFor(() => expect(result.current.error).toBe("Try again later."));
  shown();
  await waitFor(() => expect(result.current.board?.title).toBe("Plan"));
  expect(result.current.error).toBe("");
});

test("an older answer never replaces a newer one", async () => {
  const older = held();
  const newer = held();
  const { result, calls } = mount({ [read]: [() => json(board("Plan")), older.answer, newer.answer] });
  await waitFor(() => expect(result.current.board?.title).toBe("Plan"));
  shown();
  shown();
  await waitFor(() => expect(count(calls, read)).toBe(3));
  await act(async () => newer.send(json(board("Newer"))));
  await waitFor(() => expect(result.current.board?.title).toBe("Newer"));
  await act(async () => older.send(json(board("Older"))));
  await settle();
  expect(result.current.board?.title).toBe("Newer");
});

test("a reading asked before a move finished is not shown", async () => {
  const stale = held();
  const { result } = mount({
    "POST /api/cards/a/move": () => new Response(null, { status: 204 }),
    [read]: [() => json(board("Plan")), stale.answer, () => json(board("Plan", [card("b", "l1"), card("c", "l2"), card("a", "l2")]))],
  });
  await waitFor(() => expect(result.current.board?.title).toBe("Plan"));
  shown();
  await act(async () => {
    await result.current.move("a", "l2", null);
  });
  expect(listOf(result.current, "a")).toBe("l2");
  await act(async () => stale.send(json(board("Plan"))));
  await settle();
  expect(listOf(result.current, "a")).toBe("l2");
});

test("shows a move at once, and says so once the server has it", async () => {
  const post = held();
  const { result, calls } = mount({
    [move("a")]: post.answer,
    [read]: [() => json(board("Plan")), () => json(board("Plan", [card("b", "l1"), card("c", "l2"), card("a", "l2")]))],
  });
  await waitFor(() => expect(result.current.board?.title).toBe("Plan"));
  act(() => {
    void result.current.move("a", "l2", null);
  });
  expect(listOf(result.current, "a")).toBe("l2");
  await waitFor(() => expect(calls.find((call) => call.route === move("a"))?.body).toEqual({ list_id: "l2", before: null }));
  await act(async () => post.send(new Response(null, { status: 204 })));
  await waitFor(() => expect(result.current.news).toBe("Moved the card."));
  expect(listOf(result.current, "a")).toBe("l2");
});

test("two moves made one after the other do not flash back", async () => {
  const first = held();
  const second = held();
  const { result, calls } = mount({
    [move("a")]: first.answer,
    [move("b")]: second.answer,
    [read]: [
      () => json(board("Plan")),
      () => json(board("Plan", [card("b", "l1"), card("c", "l2"), card("a", "l2")])),
      () => json(board("Plan", [card("b", "l2"), card("c", "l2"), card("a", "l2")])),
    ],
  });
  await waitFor(() => expect(result.current.board?.title).toBe("Plan"));
  act(() => {
    void result.current.move("a", "l2", null);
  });
  act(() => {
    void result.current.move("b", "l2", "c");
  });
  expect(order(result.current)).toEqual(["b", "c", "a"]);
  await act(async () => first.send(new Response(null, { status: 204 })));
  await waitFor(() => expect(count(calls, read)).toBe(2));
  expect(listOf(result.current, "b")).toBe("l2");
  expect(order(result.current)).toEqual(["b", "c", "a"]);
  await waitFor(() => expect(count(calls, move("b"))).toBe(1));
  await act(async () => second.send(new Response(null, { status: 204 })));
  await waitFor(() => expect(count(calls, read)).toBe(3));
  expect(order(result.current)).toEqual(["b", "c", "a"]);
});

test("a move that fails while another is still being sent puts its card back and keeps the other", async () => {
  const failing = held();
  const waiting = held();
  const { result, calls } = mount({
    [move("a")]: failing.answer,
    [move("b")]: waiting.answer,
    [read]: [() => json(board("Plan")), () => json(board("Plan")), () => json(board("Plan", [card("a", "l1"), card("c", "l2"), card("b", "l2")]))],
  });
  await waitFor(() => expect(result.current.board?.title).toBe("Plan"));
  act(() => {
    void result.current.move("a", "l2", null);
  });
  act(() => {
    void result.current.move("b", "l2", null);
  });
  expect(listOf(result.current, "b")).toBe("l2");
  await act(async () => failing.send(json({ detail: "Changed meanwhile." }, 409)));
  await waitFor(() => expect(result.current.error).toBe("Changed meanwhile."));
  expect(listOf(result.current, "a")).toBe("l1");
  expect(listOf(result.current, "b")).toBe("l2");
  await waitFor(() => expect(count(calls, move("b"))).toBe(1));
  await settle();
  expect(listOf(result.current, "b")).toBe("l2");
  await act(async () => waiting.send(new Response(null, { status: 204 })));
  await waitFor(() => expect(count(calls, read)).toBe(3));
  expect(result.current.error).toBe("Changed meanwhile.");
  expect(order(result.current)).toEqual(["a", "c", "b"]);
});

test("leaving the page while a reading is open sets nothing, and a queued move is still sent", async () => {
  const open = held();
  const { result, calls, unmount } = mount({
    "POST /api/cards/a/move": () => new Response(null, { status: 204 }),
    [read]: [() => json(board("Plan")), open.answer],
  });
  await waitFor(() => expect(result.current.board?.title).toBe("Plan"));
  shown();
  unmount();
  await act(async () => open.send(json(board("Late"))));
  shown();
  await act(async () => {
    await result.current.move("a", "l2", null);
  });
  expect(count(calls, move("a"))).toBe(1);
  expect(count(calls, read)).toBe(2);
});

test("when the id changes, the old board's reading is ignored", async () => {
  const old = held();
  const { result, rerender } = mount({
    [read]: [() => json(board("Plan")), old.answer],
    "GET /api/boards/b2": () => json(board("Other", undefined, "b2")),
  });
  await waitFor(() => expect(result.current.board?.title).toBe("Plan"));
  shown();
  rerender({ id: "b2" });
  expect(result.current.board).toBeNull();
  await waitFor(() => expect(result.current.board?.title).toBe("Other"));
  await act(async () => old.send(json(board("Old"))));
  await settle();
  expect(result.current.board?.title).toBe("Other");
});

test("a change that ends after the board changed sets nothing on the new board", async () => {
  const failing = held();
  const { result, calls, rerender } = mount({
    [move("a")]: failing.answer,
    "GET /api/boards/b2": () => json(board("Other", undefined, "b2")),
    [read]: () => json(board("Plan")),
  });
  await waitFor(() => expect(result.current.board?.title).toBe("Plan"));
  act(() => {
    void result.current.move("a", "l2", null);
  });
  rerender({ id: "b2" });
  await waitFor(() => expect(result.current.board?.title).toBe("Other"));
  await act(async () => failing.send(json({ detail: "Changed meanwhile." }, 409)));
  await settle();
  expect(result.current.error).toBe("");
  expect(count(calls, read)).toBe(1);
});

test("says what was done and reads again after a change that works", async () => {
  const { result, calls } = mount({
    "POST /api/cards/a": () => new Response(null, { status: 204 }),
    [read]: () => json(board("Plan")),
  });
  await waitFor(() => expect(result.current.board?.title).toBe("Plan"));
  let worked = false;
  await act(async () => {
    worked = await result.current.act(() => api("POST", "/api/cards/a", { title: "Renamed" }), "Saved.");
  });
  expect(worked).toBe(true);
  expect(result.current.news).toBe("Saved.");
  await act(async () => {
    await result.current.act(() => api("POST", "/api/cards/a", { title: "Again" }));
  });
  expect(result.current.news).toBe("");
  expect(count(calls, read)).toBe(3);
});

test("says a failed change and returns false, keeps that sentence after the reading, and reads again", async () => {
  const { result, calls } = mount({
    "POST /api/cards/a": () => json({ detail: "Changed meanwhile." }, 409),
    [read]: () => json(board("Plan")),
  });
  await waitFor(() => expect(result.current.board?.title).toBe("Plan"));
  let worked = true;
  await act(async () => {
    worked = await result.current.act(() => api("POST", "/api/cards/a", { title: "Renamed" }), "Saved.");
  });
  expect(worked).toBe(false);
  expect(result.current.error).toBe("Changed meanwhile.");
  expect(result.current.news).toBe("");
  expect(count(calls, read)).toBe(2);
  expect(result.current.error).toBe("Changed meanwhile.");
});

test("a move answers the sentence of its failure, or an empty text when it worked", async () => {
  const { result } = mount({
    [move("a")]: () => json({ detail: "The board is full." }, 409),
    [move("b")]: () => new Response(null, { status: 204 }),
    [read]: () => json(board("Plan")),
  });
  await waitFor(() => expect(result.current.board?.title).toBe("Plan"));
  let failed = "unset";
  let worked = "unset";
  await act(async () => {
    failed = await result.current.move("a", "l2", null);
  });
  await act(async () => {
    worked = await result.current.move("b", "l2", null);
  });
  expect(failed).toBe("The board is full.");
  expect(worked).toBe("");
});
