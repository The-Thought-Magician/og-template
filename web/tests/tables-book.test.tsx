import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, test, vi } from "vitest";
import BookPage from "@/app/tables/[id]/page";
import type { Book, BookTable } from "@/lib/api";
import { router, url } from "./navigation";
import { Boundary, config, json, notFoundDigest, open } from "./server";

const on = { "GET /api/config": () => json({ ...config, tables: true }) };
const tasks: BookTable = {
  id: "t1",
  title: "Tasks",
  rows: 2,
  columns: [{ id: "c1", title: "Name", kind: "text", options: {} }],
  views: [{ id: "v1", title: "Grid", kind: "grid", options: {}, shared: null }],
};
const projects: BookTable = {
  id: "t2",
  title: "Projects",
  rows: 0,
  columns: [{ id: "c2", title: "Name", kind: "text", options: {} }],
  views: [{ id: "v2", title: "Board", kind: "board", options: { by: "c2" }, shared: null }],
};
const book = (role = "member", tables: BookTable[] = [tasks, projects]): Book => ({
  id: "i1",
  title: "Plan",
  colour: "blue",
  archived: false,
  team_id: "t1",
  role: role as Book["role"],
  people: [],
  tables,
});
const page = { "POST /api/tables/t1/query": () => json({ rows: [], total: 0, next: null }) };

beforeEach(() => {
  vi.clearAllMocks();
});

afterEach(() => {
  url.search = "";
});

describe("the book page", () => {
  test("is not there while the feature is off", async () => {
    open(
      <Boundary>
        <BookPage />
      </Boundary>,
    );
    expect(await screen.findByText(notFoundDigest)).toBeInTheDocument();
  });

  test("is not there for a book that is missing", async () => {
    open(
      <Boundary>
        <BookPage />
      </Boundary>,
      { ...on, "GET /api/books/i1": () => json({ detail: "No." }, 404) },
    );
    expect(await screen.findByText(notFoundDigest)).toBeInTheDocument();
  });

  test("shows the tables as tabs and the open table's grid", async () => {
    url.search = "table=t1";
    open(<BookPage />, { ...on, ...page, "GET /api/books/i1": () => json(book()) });
    expect(await screen.findByRole("heading", { name: "Plan" })).toBeInTheDocument();
    expect(within(screen.getByRole("navigation", { name: "Tables" })).getByRole("link", { name: "Tasks" })).toHaveAttribute("aria-current", "page");
    expect(screen.getByRole("searchbox", { name: "Search this table" })).toBeInTheDocument();
  });

  test("shows a view that is not a grid as that view", async () => {
    url.search = "table=t2";
    open(<BookPage />, { ...on, "POST /api/tables/t2/query": () => json({ rows: [], total: 0, next: null }), "GET /api/books/i1": () => json(book()) });
    expect(await screen.findByRole("region", { name: "Lanes" })).toBeInTheDocument();
  });

  test("shows the first table and view when the address names none", async () => {
    open(<BookPage />, { ...on, ...page, "GET /api/books/i1": () => json(book()) });
    expect(await screen.findByRole("searchbox", { name: "Search this table" })).toBeInTheDocument();
    expect(within(screen.getByRole("navigation", { name: "Views" })).getByRole("link", { name: "Grid" })).toHaveAttribute("aria-current", "page");
  });

  test("lists the views of the open table, and marks only the open one", async () => {
    url.search = "table=t1&view=v1b";
    const twoViews: BookTable = {
      ...tasks,
      views: [
        { id: "v1", title: "Grid", kind: "grid", options: {}, shared: null },
        { id: "v1b", title: "Done", kind: "grid", options: {}, shared: null },
      ],
    };
    open(<BookPage />, { ...on, ...page, "GET /api/books/i1": () => json(book("member", [twoViews, projects])) });
    const views = within(await screen.findByRole("navigation", { name: "Views" }));
    expect(views.getByRole("link", { name: "Done" })).toHaveAttribute("aria-current", "page");
    expect(views.getByRole("link", { name: "Grid" })).not.toHaveAttribute("aria-current");
  });

  test("says when the book has no table", async () => {
    open(<BookPage />, { ...on, "GET /api/books/i1": () => json(book("member", [])) });
    expect(await screen.findByText("This book has no tables.")).toBeInTheDocument();
  });

  test("says when the book is archived", async () => {
    open(<BookPage />, { ...on, "GET /api/books/i1": () => json({ ...book(), archived: true }) });
    expect(await screen.findByText("This book is archived.")).toBeInTheDocument();
  });

  test("the table changes open in a panel, and Close shuts it", async () => {
    url.search = "table=t1";
    const user = userEvent.setup();
    open(<BookPage />, { ...on, ...page, "GET /api/books/i1": () => json(book()) });
    await user.click(await screen.findByRole("button", { name: "Change the tables" }));
    const panel = screen.getByRole("dialog", { name: "Change the tables" });
    expect(within(panel).getByRole("form", { name: "New table" })).toBeInTheDocument();
    await user.click(within(panel).getByRole("button", { name: "Close" }));
    expect(screen.queryByRole("dialog", { name: "Change the tables" })).not.toBeInTheDocument();
  });

  test("a viewer sees the tables and no change", async () => {
    url.search = "table=t1";
    open(<BookPage />, { ...on, ...page, "GET /api/books/i1": () => json(book("viewer")) });
    expect(await screen.findByRole("link", { name: "Projects" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Add the table" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Rename the table" })).not.toBeInTheDocument();
  });

  test("a read that fails shows its sentence", async () => {
    open(<BookPage />, { ...on, "GET /api/books/i1": () => json({ detail: "Busy." }, 500) });
    expect(await screen.findByRole("alert")).toHaveTextContent("Busy.");
  });

  test("a loading book says so", async () => {
    open(<BookPage />, { ...on, "GET /api/books/i1": () => new Promise(() => undefined) });
    await screen.findByRole("heading", { name: "Book" });
    expect(screen.getByText("Loading")).toBeInTheDocument();
  });
});

describe("the order of the page", () => {
  test("shows the tables and the rows above the AI panels", async () => {
    url.search = "table=t1";
    const row = { id: "r1", cells: { c1: "Ada" }, sample: false };
    open(<BookPage />, {
      ...page,
      "POST /api/tables/t1/query": () => json({ rows: [row], total: 1, next: null }),
      "GET /api/config": () => json({ ...config, tables: true, ai: true }),
      "GET /api/books/i1": () => json(book()),
    });
    const tables = await screen.findByRole("navigation", { name: "Tables" });
    const rows = await screen.findByRole("searchbox", { name: "Search this table" });
    const grid = await screen.findByRole("grid");
    const menu = screen.getByRole("button", { name: "More" });
    const change = screen.getByRole("button", { name: "Change it" });
    expect(tables.compareDocumentPosition(rows) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(menu.compareDocumentPosition(grid) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    // The AI button is in the page head, so it comes before the grid and the rows below it.
    expect(change.compareDocumentPosition(grid) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    // The export is in the More panel, which holds the rest of the view's settings.
    await userEvent.click(menu);
    expect(screen.getByRole("button", { name: "Export as CSV" })).toBeInTheDocument();
  });

  test("keeps one 'More' button when the book is read again, with no duplicate-key warning", async () => {
    const user = userEvent.setup();
    url.search = "table=t1";
    const error = vi.spyOn(console, "error").mockImplementation(() => {});
    open(<BookPage />, { ...on, ...page, "GET /api/books/i1": () => json(book()), "POST /api/tables/t1/move": () => new Response(null, { status: 204 }) });
    await user.click(await screen.findByText("Change the tables"));
    await user.click(screen.getByRole("button", { name: "Move the table right" }));
    expect(await screen.findByText("Moved Tasks.")).toBeInTheDocument();
    expect(screen.getAllByRole("button", { name: "More" })).toHaveLength(1);
    expect(error.mock.calls.some((args) => String(args[0]).includes("same key"))).toBe(false);
  });
});

describe("tables of the book", () => {
  test("adds a table and opens it", async () => {
    const user = userEvent.setup();
    const calls = open(<BookPage />, { ...on, ...page, "GET /api/books/i1": () => json(book()), "POST /api/books/i1/tables": () => json({ id: "t9", title: "Stock" }, 201) });
    await user.click(await screen.findByText("Change the tables"));
    const add = await screen.findByRole("form", { name: "New table" });
    await user.type(within(add).getByRole("textbox", { name: "Table name" }), "Stock");
    await user.click(screen.getByRole("button", { name: "Add the table" }));
    expect(router.push).toHaveBeenCalledWith("/tables/i1?table=t9");
    expect(calls.find((call) => call.route === "POST /api/books/i1/tables")?.body).toEqual({ title: "Stock" });
  });

  test("a table that cannot be added shows its sentence", async () => {
    const user = userEvent.setup();
    open(<BookPage />, { ...on, ...page, "GET /api/books/i1": () => json(book()), "POST /api/books/i1/tables": () => json({ detail: "This book has 50 tables." }, 409) });
    await user.click(await screen.findByText("Change the tables"));
    const add = await screen.findByRole("form", { name: "New table" });
    await user.type(within(add).getByRole("textbox", { name: "Table name" }), "Stock");
    await user.click(screen.getByRole("button", { name: "Add the table" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("This book has 50 tables.");
  });

  test("renames the open table", async () => {
    const user = userEvent.setup();
    url.search = "table=t1";
    const calls = open(<BookPage />, { ...on, ...page, "GET /api/books/i1": () => json(book()), "POST /api/tables/t1": () => new Response(null, { status: 204 }) });
    await user.click(await screen.findByText("Change the tables"));
    const form = await screen.findByRole("form", { name: "Rename Tasks" });
    const name = within(form).getByRole("textbox", { name: "Table name" });
    await user.clear(name);
    await user.type(name, "Work");
    await user.click(within(form).getByRole("button", { name: "Rename the table" }));
    expect(await screen.findByRole("status")).toHaveTextContent("Renamed the table to Work.");
    expect(calls.find((call) => call.route === "POST /api/tables/t1")?.body).toEqual({ title: "Work" });
  });

  test("moves the open table right, and the left arrow is off for the first", async () => {
    const user = userEvent.setup();
    url.search = "table=t1";
    const calls = open(<BookPage />, { ...on, ...page, "GET /api/books/i1": () => json(book()), "POST /api/tables/t1/move": () => new Response(null, { status: 204 }) });
    await user.click(await screen.findByText("Change the tables"));
    expect(await screen.findByRole("button", { name: "Move the table left" })).toBeDisabled();
    await user.click(screen.getByRole("button", { name: "Move the table right" }));
    expect(calls.find((call) => call.route === "POST /api/tables/t1/move")?.body).toEqual({ before: null });
  });

  test("moves a table left in front of the one before it", async () => {
    const user = userEvent.setup();
    url.search = "table=t2";
    const calls = open(<BookPage />, { ...on, ...page, "GET /api/books/i1": () => json(book()), "POST /api/tables/t2/move": () => new Response(null, { status: 204 }) });
    await user.click(await screen.findByText("Change the tables"));
    await user.click(await screen.findByRole("button", { name: "Move the table left" }));
    expect(calls.find((call) => call.route === "POST /api/tables/t2/move")?.body).toEqual({ before: "t1" });
    expect(screen.getByRole("button", { name: "Move the table right" })).toBeDisabled();
  });

  test("removes the open table after asking, and goes to the first", async () => {
    const user = userEvent.setup();
    url.search = "table=t2";
    const calls = open(<BookPage />, { ...on, ...page, "GET /api/books/i1": () => json(book()), "DELETE /api/tables/t2": () => new Response(null, { status: 204 }) });
    await user.click(await screen.findByText("Change the tables"));
    await user.click(await screen.findByRole("button", { name: "Remove this table" }));
    await user.click(screen.getByRole("button", { name: "Remove the table" }));
    expect(await screen.findByRole("status")).toHaveTextContent("Removed Projects.");
    expect(calls.some((call) => call.route === "DELETE /api/tables/t2")).toBe(true);
    expect(router.replace).toHaveBeenCalledWith("/tables/i1");
  });

  test("keeps the table when its removal is refused", async () => {
    const user = userEvent.setup();
    url.search = "table=t2";
    open(<BookPage />, { ...on, ...page, "POST /api/tables/t2/query": () => json({ rows: [], total: 0, next: null }), "GET /api/books/i1": () => json(book()), "DELETE /api/tables/t2": () => json({ detail: "Not allowed." }, 403) });
    await user.click(await screen.findByText("Change the tables"));
    await user.click(await screen.findByRole("button", { name: "Remove this table" }));
    await user.click(screen.getByRole("button", { name: "Remove the table" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Not allowed.");
    expect(router.replace).not.toHaveBeenCalled();
  });

  test("does not offer to remove the only table", async () => {
    const user = userEvent.setup();
    url.search = "table=t1";
    open(<BookPage />, { ...on, ...page, "GET /api/books/i1": () => json(book("member", [tasks])) });
    await user.click(await screen.findByText("Change the tables"));
    expect(await screen.findByRole("button", { name: "Move the table right" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Remove this table" })).not.toBeInTheDocument();
  });
});

describe("search in the book", () => {
  test("finds rows in every table and links each to its row", async () => {
    const user = userEvent.setup();
    const calls = open(<BookPage />, {
      ...on,
      ...page,
      "GET /api/books/i1": () => json(book()),
      "POST /api/books/i1/search": () => json([{ table_id: "t1", row_id: "r1", name: "Ada", column_id: "c1", text: "Ada Lovelace" }]),
    });
    await user.click(await screen.findByRole("button", { name: "Search in this book" }));
    await user.type(await screen.findByRole("searchbox", { name: "Search in this book" }), "ada");
    await user.click(screen.getByRole("button", { name: "Search" }));
    expect(await screen.findByRole("link", { name: "Ada" })).toHaveAttribute("href", "/tables/i1?table=t1&row=r1");
    expect(screen.getByText(/in Tasks, Ada Lovelace/)).toBeInTheDocument();
    expect(calls.find((call) => call.route === "POST /api/books/i1/search")?.body).toEqual({ search: "ada" });
  });

  test("says when nothing is found", async () => {
    const user = userEvent.setup();
    open(<BookPage />, { ...on, ...page, "GET /api/books/i1": () => json(book()), "POST /api/books/i1/search": () => json([]) });
    await user.click(await screen.findByRole("button", { name: "Search in this book" }));
    await user.click(await screen.findByRole("button", { name: "Search" }));
    expect(await screen.findByText("No rows found.")).toBeInTheDocument();
  });

  test("a failed search shows its sentence", async () => {
    const user = userEvent.setup();
    open(<BookPage />, { ...on, ...page, "GET /api/books/i1": () => json(book()), "POST /api/books/i1/search": () => json({ detail: "Too slow." }, 422) });
    await user.click(await screen.findByRole("button", { name: "Search in this book" }));
    await user.click(await screen.findByRole("button", { name: "Search" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Too slow.");
  });
});
