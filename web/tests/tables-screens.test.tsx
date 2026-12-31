import { screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, test, vi } from "vitest";
import BookPage from "@/app/tables/[id]/page";
import type { Book, BookTable } from "@/lib/api";
import { router, url } from "./navigation";
import { json, open } from "./server";

const table: BookTable = {
  id: "t1",
  title: "Tasks",
  rows: 1,
  columns: [
    { id: "n1", title: "Name", kind: "text", options: {} },
    { id: "a1", title: "Amount", kind: "number", options: {} },
  ],
  views: [{ id: "v1", title: "Grid", kind: "grid", options: {}, shared: null }],
};
const book: Book = { id: "i1", title: "Plan", colour: "blue", archived: false, team_id: "t1", role: "member", people: [], tables: [table] };
const routes = {
  "GET /api/config": () => json({ app_name: "Acme", insights: false, boards: false, tables: true, teams: true, payments: false, invoices: false, portal: false, files: false, free_daily_limit: 5, pro_daily_limit: 50, pro_price: null, sign_in: [], realtime: false, platforms: {}, settings: {}, connect_sites: [] }),
  "GET /api/auth/me": () => json({ id: "u1", email: "ada@example.com", name: null, email_confirmed: true, plan: "free", used_today: 0, daily_limit: 5, assistant: false }),
  "GET /api/books/i1": () => json(book),
  "POST /api/tables/t1/query": () => json({ rows: [{ id: "r1", cells: { n1: "Ada task", a1: "12.5" } }], total: 1, next: null }),
  "GET /api/rows/r1": () => json({ id: "r1", cells: { n1: "Ada task", a1: "12.5" }, comments: 0 }),
  "GET /api/rows/r1/comments": () => json([]),
  "GET /api/rows/r1/history": () => json([]),
};

beforeEach(() => {
  url.search = "table=t1&view=v1";
});

afterEach(() => {
  url.search = "";
  vi.restoreAllMocks();
});

describe("the row in the address", () => {
  test("a row named in the address opens over the grid", async () => {
    url.search = "table=t1&view=v1&row=r1";
    open(<BookPage />, routes);
    expect(await screen.findByRole("heading", { name: "Ada task" })).toBeInTheDocument();
  });

  test("Open on a row puts the row into the address", async () => {
    open(<BookPage />, routes);
    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: "Open row 1" }));
    expect(router.push).toHaveBeenCalledWith("/?table=t1&view=v1&row=r1");
  });
});

describe("the filter of a view", () => {
  test("Close takes the row out of the address", async () => {
    url.search = "table=t1&view=v1&row=r1";
    open(<BookPage />, routes);
    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: "Close" }));
    expect(router.push).toHaveBeenCalledWith("/?table=t1&view=v1");
  });

  test("a condition is saved as the view's filter, and the book is read again", async () => {
    const calls = open(<BookPage />, { ...routes, "POST /api/views/v1": () => new Response(null, { status: 204 }) });
    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: "Filter and sort" }));
    await user.click(screen.getByRole("button", { name: "Add a condition" }));
    expect(screen.getByText("Not saved")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Save the view" }));
    await vi.waitFor(() => expect(calls.some((call) => call.route === "POST /api/views/v1")).toBe(true));
    expect(calls.find((call) => call.route === "POST /api/views/v1")!.body).toEqual({ options: { filter: { all: [{ column: "n1", op: "is", value: "" }] }, sort: [] } });
    expect(await screen.findByText("Saved the view.")).toBeInTheDocument();
  });

  test("Put back returns the filter to the saved view", async () => {
    open(<BookPage />, routes);
    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: "Filter and sort" }));
    await user.click(screen.getByRole("button", { name: "Add a condition" }));
    await user.click(screen.getByRole("button", { name: "Put back" }));
    expect(screen.queryByText("Not saved")).not.toBeInTheDocument();
  });
});
