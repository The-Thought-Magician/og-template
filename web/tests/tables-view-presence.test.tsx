import { act, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { expect, test, vi } from "vitest";
import BookPage from "@/app/tables/[id]/page";
import type { Book, BookTable, TableRow } from "@/lib/api";
import { listen } from "@/lib/live";
import { router, url } from "./navigation";
import { config, json, open } from "./server";

vi.mock("@/lib/live", () => ({ listen: vi.fn(() => () => {}) }));

const people: BookTable = {
  id: "t1",
  title: "People",
  rows: 2,
  columns: [{ id: "c1", title: "Name", kind: "text", options: {} }],
  views: [{ id: "v2", title: "Cards", kind: "gallery", options: {}, shared: null }],
};
const book = (): Book => ({ id: "i1", title: "Guests", colour: "blue", archived: false, team_id: "t1", role: "member", people: [], tables: [people] });
const ana: TableRow = { id: "r1", cells: { c1: "Ana" } };
const ben: TableRow = { id: "r2", cells: { c1: "Ben" } };
const cy: TableRow = { id: "r3", cells: { c1: "Cy" } };
const page = (routes: Record<string, unknown> = {}) =>
  open(<BookPage />, {
    "GET /api/config": () => json({ ...config, tables: true, realtime: true }),
    "GET /api/books/i1": () => json(book()),
    "GET /api/tables/t1/forms": () => json([]),
    "POST /api/presence": () => new Response(null, { status: 204 }),
    "GET /api/rows/r1": () => json({ ...ana, comments: 0 }),
    "GET /api/rows/r2": () => json({ ...ben, comments: 0 }),
    "GET /api/rows/r1/comments": () => json([]),
    "GET /api/rows/r2/comments": () => json([]),
    "GET /api/rows/r1/history": () => json([]),
    "GET /api/rows/r2/history": () => json([]),
    ...routes,
  });

type Change = { kind: string; id: string; [field: string]: string };

/** Sends one live change to every listener the page has opened. */
function deliver(change: Change) {
  act(() => {
    for (const call of vi.mocked(listen).mock.calls) (call as unknown as [{ change: (change: Change) => void }])[0].change(change);
  });
}

test("a gallery view says where each person is: on this view", async () => {
  url.search = "table=t1&view=v2";
  url.pathname = "/tables/i1";
  page({ "POST /api/tables/t1/query": () => json({ rows: [ana, ben], total: 2, next: null }) });
  await screen.findByRole("button", { name: "Ana" });
  deliver({ kind: "presence", id: "u2", name: "Bob", box: "i1", row: "", column: "", card: "", editing: "0", time: "2026-12-31T10:00:00Z" });
  expect(await screen.findByText("Bob is on this view")).toBeInTheDocument();
});

test("a person on another book is not shown here", async () => {
  url.search = "table=t1&view=v2";
  url.pathname = "/tables/i1";
  page({ "POST /api/tables/t1/query": () => json({ rows: [ana], total: 1, next: null }) });
  await screen.findByRole("button", { name: "Ana" });
  deliver({ kind: "presence", id: "u2", name: "Bob", box: "other", row: "", column: "", card: "", editing: "0", time: "2026-12-31T10:00:00Z" });
  expect(screen.queryByText("Bob is on this view")).toBeNull();
});

test("a change by another member shows without a reload", async () => {
  url.search = "table=t1&view=v2";
  url.pathname = "/tables/i1";
  page({ "POST /api/tables/t1/query": [() => json({ rows: [ana], total: 1, next: null }), () => json({ rows: [ana, cy], total: 2, next: null })] });
  await screen.findByRole("button", { name: "Ana" });
  deliver({ kind: "book", id: "i1" });
  expect(await screen.findByRole("button", { name: "Cy" })).toBeInTheDocument();
});

test("the row panel moves through the rows the view shows", async () => {
  url.search = "table=t1&view=v2";
  url.pathname = "/tables/i1";
  router.push.mockImplementation((href: string) => {
    url.search = href.split("?")[1] ?? "";
  });
  const calls = page({ "POST /api/tables/t1/query": () => json({ rows: [ana, ben], total: 2, next: null }) });
  await userEvent.click(await screen.findByRole("button", { name: "Ana" }));
  expect(await screen.findByRole("button", { name: "Previous row" })).toBeDisabled();
  await userEvent.click(screen.getByRole("button", { name: "Next row" }));
  await waitFor(() => expect(calls.some((call) => call.route === "GET /api/rows/r2")).toBe(true));
  expect(router.push).toHaveBeenLastCalledWith("/tables/i1?table=t1&view=v2&row=r2");
});
