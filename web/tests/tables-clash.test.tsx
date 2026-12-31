import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, expect, test, vi } from "vitest";
import { SessionProvider } from "@/components/session";
import { TableBody } from "@/components/tables/table-body";
import type { Book, BookTable, TablePage, TableView } from "@/lib/api";
import { draftOf } from "@/lib/table-filter";
import { config, json, serve, user } from "./server";

afterEach(() => {
  vi.restoreAllMocks();
});

const table: BookTable = { id: "t1", title: "Tasks", rows: 1, columns: [{ id: "c1", title: "Name", kind: "text", options: {} }], views: [] };
const view: TableView = { id: "v1", title: "Grid", kind: "grid", options: {}, shared: null };
const book: Book = { id: "b1", title: "Plan", colour: "blue", archived: false, team_id: "t1", role: "member", people: [], tables: [table] };
const page = (cells: Record<string, unknown>) => () => json({ rows: [{ id: "r1", cells }], total: 1, next: null } satisfies TablePage);
const saved = (cells: Record<string, unknown>) => () => json([{ id: "r1", cells }]);

function body(version: number) {
  return (
    <SessionProvider>
      <TableBody book={book} table={table} view={view} act={async () => true} version={version} draft={draftOf(view)} search="" />
    </SessionProvider>
  );
}

test("a save that a later save replaces shows both values, and the person keeps theirs or the saved one", async () => {
  const typist = userEvent.setup();
  const calls = serve({
    "GET /api/config": () => json({ ...config, tables: true }),
    "GET /api/auth/me": () => json(user),
    "POST /api/tables/t1/query": [page({ c1: "vr1" }), page({ c1: "theirs" }), page({ c1: "later" }), page({})],
    "POST /api/tables/t1/rows/change": [saved({}), saved({}), saved({ c1: "new" })],
  });
  const saves = () => calls.filter((call) => call.route === "POST /api/tables/t1/rows/change").length;
  const { rerender } = render(body(0));

  // Ada clears the cell, which is saved as empty.
  await typist.click(await screen.findByRole("gridcell", { name: "Name: vr1" }));
  await typist.keyboard("{Enter}");
  const input = screen.getByRole("textbox", { name: "Name" });
  await typist.clear(input);
  await typist.keyboard("{Enter}");
  await waitFor(() => expect(saves()).toBe(1));

  // Someone else saves "theirs" after it. Ada keeps her empty cell.
  rerender(body(1));
  expect(await screen.findByRole("alert")).toHaveTextContent("Your value: Empty. Saved now: theirs.");
  await typist.click(screen.getByRole("button", { name: "Keep mine" }));
  await waitFor(() => expect(saves()).toBe(2));
  await waitFor(() => expect(screen.queryByRole("alert")).not.toBeInTheDocument());

  // Someone saves "later" next. Ada uses the saved value and nothing is sent.
  rerender(body(2));
  expect(await screen.findByRole("alert")).toHaveTextContent("Saved now: later.");
  await typist.click(screen.getByRole("button", { name: "Use the saved one" }));
  await waitFor(() => expect(screen.queryByRole("alert")).not.toBeInTheDocument());
  expect(saves()).toBe(2);

  // Ada types "new", and then someone clears the cell.
  await typist.click(await screen.findByRole("gridcell", { name: "Name: later" }));
  await typist.keyboard("{Enter}");
  const again = screen.getByRole("textbox", { name: "Name" });
  await typist.clear(again);
  await typist.type(again, "new{Enter}");
  await waitFor(() => expect(saves()).toBe(3));
  rerender(body(3));
  expect(await screen.findByRole("alert")).toHaveTextContent("Saved now: Empty.");
  await typist.click(screen.getByRole("button", { name: "Use the saved one" }));
  await waitFor(() => expect(screen.queryByRole("alert")).not.toBeInTheDocument());
});

test("a save the server answers without its row keeps nothing of ours", async () => {
  const typist = userEvent.setup();
  const calls = serve({
    "GET /api/config": () => json({ ...config, tables: true }),
    "GET /api/auth/me": () => json(user),
    "POST /api/tables/t1/query": [page({ c1: "vr1" }), page({ c1: "theirs" })],
    "POST /api/tables/t1/rows/change": () => json([]),
  });
  const { rerender } = render(body(0));
  await typist.click(await screen.findByRole("gridcell", { name: "Name: vr1" }));
  await typist.keyboard("{Enter}");
  const input = screen.getByRole("textbox", { name: "Name" });
  await typist.clear(input);
  await typist.type(input, "new{Enter}");
  await waitFor(() => expect(calls.filter((call) => call.route === "POST /api/tables/t1/rows/change")).toHaveLength(1));
  rerender(body(1));
  await waitFor(() => expect(calls.filter((call) => call.route === "POST /api/tables/t1/query")).toHaveLength(2));
  expect(screen.queryByRole("alert")).not.toBeInTheDocument();
});
