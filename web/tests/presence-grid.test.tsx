import { act, cleanup, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { PresenceProvider } from "@/components/presence";
import { type GridProps, Grid } from "@/components/tables/grid";
import type { Book, BookTable, TableRow, TableView } from "@/lib/api";
import { listen } from "@/lib/live";
import { contextOf } from "@/lib/tables";
import { config, json, open } from "./server";

vi.mock("@/lib/live", () => ({ listen: vi.fn(() => () => {}) }));

const table: BookTable = { id: "t1", title: "Tasks", rows: 2, columns: [{ id: "c1", title: "Name", kind: "text", options: {} }], views: [] };
const view: TableView = { id: "v1", title: "Grid", kind: "grid", options: {}, shared: null };
const book: Book = { id: "b1", title: "Plan", colour: "blue", archived: false, team_id: "t1", role: "member", people: [], tables: [table] };
const rows: TableRow[] = [
  { id: "r1", cells: { c1: "Plan" } },
  { id: "r2", cells: { c1: "Other" } },
];
const props: GridProps = {
  book,
  table,
  view,
  ctx: contextOf(book, "UTC"),
  rows,
  total: 2,
  hasMore: false,
  act: vi.fn(async () => true),
  edit: vi.fn(async () => true),
  remove: vi.fn(async () => true),
  add: vi.fn(async () => true),
  move: vi.fn(async () => true),
  reload: vi.fn(),
  more: vi.fn(),
  open: vi.fn(),
};
const on = { "GET /api/config": () => json({ ...config, realtime: true }), "POST /api/presence": () => new Response(null, { status: 204 }) };

beforeEach(() => {
  vi.clearAllMocks();
  vi.useFakeTimers({ shouldAdvanceTime: true });
});

afterEach(() => {
  cleanup();
  vi.useRealTimers();
});

test("the grid sends the cell it is on, and names whoever is editing that cell", async () => {
  const calls = open(
    <PresenceProvider scope="b1">
      <Grid {...props} />
    </PresenceProvider>,
    on,
  );
  await waitFor(() => expect(vi.mocked(listen)).toHaveBeenCalled());
  const [handlers] = vi.mocked(listen).mock.calls[0];
  act(() => {
    handlers.change({ kind: "presence", id: "u2", name: "Bob", box: "b1", row: "r1", column: "c1", card: "", editing: "1", time: "t" });
  });
  expect(await screen.findByText("Bob is editing this")).toBeVisible();
  expect(screen.getByText("Bob is editing row 1, Name")).toBeInTheDocument();
  await act(async () => {
    vi.advanceTimersByTime(2000);
  });
  expect(calls.find((call) => call.route === "POST /api/presence")?.body).toEqual({ kind: "book", id: "b1", row: "r1", column: "c1", editing: false });
});

test("a grid with no rows sends only the book", async () => {
  const calls = open(
    <PresenceProvider scope="b1">
      <Grid {...props} rows={[]} total={0} />
    </PresenceProvider>,
    on,
  );
  await waitFor(() => expect(vi.mocked(listen)).toHaveBeenCalled());
  await act(async () => {
    vi.advanceTimersByTime(2000);
  });
  expect(calls.find((call) => call.route === "POST /api/presence")?.body).toEqual({ kind: "book", id: "b1", editing: false });
});
