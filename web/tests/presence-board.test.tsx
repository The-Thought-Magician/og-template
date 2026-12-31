import { act, cleanup, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import BoardPage from "@/app/boards/[id]/page";
import type { Board, CardSummary } from "@/lib/api";
import { listen } from "@/lib/live";
import { config, json, open } from "./server";

vi.mock("@/lib/live", () => ({ listen: vi.fn(() => () => {}) }));

const card = (id: string, title: string): CardSummary => ({ id, list_id: "l1", title, due_at: null, due_done: false, label_ids: [], people_ids: [], checklist: { done: 0, total: 0 }, comment_count: 0, file_count: 0, has_description: false });
const plan: Board = {
  id: "i1",
  title: "Plan",
  colour: "blue",
  archived: false,
  template: false,
  shared: false,
  team_id: "t1",
  role: "member",
  lists: [{ id: "l1", title: "To do" }],
  labels: [],
  people: [],
  cards: [card("a", "Write")],
};
const on = {
  "GET /api/config": () => json({ ...config, boards: true, realtime: true }),
  "GET /api/boards/i1": () => json(plan),
  "POST /api/presence": () => new Response(null, { status: 204 }),
};
const message = (over: Record<string, string>) => ({ kind: "presence", id: "u2", name: "Bob", box: "i1", row: "", column: "", card: "a", editing: "0", time: "t", ...over });

beforeEach(() => {
  vi.clearAllMocks();
  vi.useFakeTimers({ shouldAdvanceTime: true });
});

afterEach(() => {
  cleanup();
  vi.useRealTimers();
});

test("the board shows who is here and on which card, and sends the open card", async () => {
  const calls = open(<BoardPage />, { ...on, "GET /api/boards/i1/archive?offset=0": () => json([]) });
  await waitFor(() => expect(vi.mocked(listen)).toHaveBeenCalled());
  const handlers = vi.mocked(listen).mock.calls.map(([heard]) => heard);
  act(() => {
    for (const heard of handlers) heard.change(message({}));
    for (const heard of handlers) heard.change(message({ id: "u3", name: "Cy", card: "zz" }));
  });
  expect(await screen.findByText('Bob is on the card "Write"')).toBeInTheDocument();
  expect(screen.getByText("Cy is on a card not on this board")).toBeInTheDocument();
  await act(async () => {
    vi.advanceTimersByTime(2000);
  });
  expect(calls.find((call) => call.route === "POST /api/presence")?.body).toEqual({ kind: "board", id: "i1" });
});
