import { cleanup, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, test, vi } from "vitest";
import { ViewMenu } from "@/components/tables/view-menu";
import type { Book, BookTable, Role, TableColumn, TableView } from "@/lib/api";
import { EMPTY_DRAFT } from "@/lib/table-filter";
import { json, open } from "./server";
import { router } from "./navigation";

const col = (id: string, title: string, kind: TableColumn["kind"], options: Record<string, unknown> = {}): TableColumn => ({ id, title, kind, options });
const columns = [
  col("n1", "Name", "text"),
  col("a1", "Amount", "number", { decimals: 2 }),
  col("d1", "Due", "date"),
  col("s1", "Status", "choice", { choices: [{ id: "x1", name: "Doing", colour: "blue" }] }),
  col("f1", "Files", "file"),
  col("l1", "Notes", "long_text"),
];
const grid: TableView = { id: "v1", title: "Grid", kind: "grid", options: {}, shared: null };
const board: TableView = { id: "v2", title: "Board", kind: "board", options: { by: "s1" }, shared: null };
const table = (views: TableView[]): BookTable => ({ id: "t1", title: "Tasks", rows: 0, columns, views });
const book = (role: Role, views: TableView[]): Book => ({
  id: "b1",
  title: "Plan",
  colour: "blue",
  archived: false,
  team_id: "t",
  role,
  people: [],
  tables: [table(views)],
});

// The router is shared by the tests of this file, so its calls are cleared before each one.
beforeEach(() => {
  vi.clearAllMocks();
});

afterEach(() => {
  vi.restoreAllMocks();
});

async function setup(options: { role?: Role; views?: TableView[]; view?: TableView; routes?: Record<string, () => Response> } = {}) {
  const views = options.views ?? [grid, board];
  const act = vi.fn(async (change: () => Promise<unknown>) => {
    try {
      await change();
      return true;
    } catch {
      return false;
    }
  });
  const calls = open(<ViewMenu book={book(options.role ?? "member", views)} table={table(views)} view={options.view ?? grid} act={act} draft={EMPTY_DRAFT} search="" />, options.routes);
  await waitFor(() => expect(screen.queryByText("Loading")).toBeNull());
  return { act, calls, user: userEvent.setup() };
}

/** Opens the panel of the toolbar: Columns for the columns, More for the rest of the view's settings. */
async function openMenu(user: ReturnType<typeof userEvent.setup>, name: "Columns" | "More" = "More") {
  await user.click(await screen.findByRole("button", { name }));
}

describe("who sees the menu", () => {
  test("a viewer sees only More, with the export, and no settings", async () => {
    await setup({ role: "viewer" });
    expect(screen.queryByRole("button", { name: "Columns" })).toBeNull();
    await userEvent.click(screen.getByRole("button", { name: "More" }));
    expect(screen.getByRole("button", { name: "Export as CSV" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Save as template" })).toBeNull();
    expect(screen.queryByRole("textbox", { name: "View name" })).toBeNull();
  });
});

describe("the public link in the menu", () => {
  test("an owner sees the public link of the view, and a member does not", async () => {
    const owner = await setup({ role: "owner" });
    await openMenu(owner.user);
    expect(await screen.findByRole("heading", { name: "Public link" })).toBeInTheDocument();
    cleanup();

    const member = await setup({ role: "member" });
    await openMenu(member.user);
    await screen.findByRole("button", { name: "Remove this view" });
    expect(screen.queryByRole("heading", { name: "Public link" })).not.toBeInTheDocument();
  });
});

describe("the view itself", () => {
  test("a view is renamed", async () => {
    const { act, calls, user } = await setup();
    await openMenu(user);
    const name = screen.getByRole("textbox", { name: "View name" });
    await user.clear(name);
    await user.type(name, "Plans");
    await user.click(screen.getByRole("button", { name: "Rename the view" }));
    expect(act).toHaveBeenCalledWith(expect.any(Function), "Renamed the view to Plans.");
    expect(calls.find((call) => call.route === "POST /api/views/v1")!.body).toEqual({ title: "Plans" });
  });

  test("a view is copied, and the copy is opened", async () => {
    const { user } = await setup({ routes: { "POST /api/views/v1/copy": () => json({ id: "v9", title: "Grid copy", kind: "grid", options: {}, shared: null }, 201) } });
    await openMenu(user);
    await user.click(screen.getByRole("button", { name: "Copy this view" }));
    await vi.waitFor(() => expect(router.push).toHaveBeenCalledWith("/tables/b1?table=t1&view=v9"));
  });

  test("a view moves left or right among the views, and the first cannot move left", async () => {
    const first = await setup({ routes: { "POST /api/views/v1/move": () => new Response(null, { status: 204 }) } });
    await openMenu(first.user);
    expect(screen.getByRole("button", { name: "Move the view left" })).toBeDisabled();
    await first.user.click(screen.getByRole("button", { name: "Move the view right" }));
    expect(first.calls.find((call) => call.route === "POST /api/views/v1/move")!.body).toEqual({ before: null });
  });

  test("a view with another view after the next one moves right before that view", async () => {
    const third: TableView = { id: "v3", title: "Third", kind: "grid", options: {}, shared: null };
    const { user, calls } = await setup({ views: [grid, board, third], routes: { "POST /api/views/v1/move": () => new Response(null, { status: 204 }) } });
    await openMenu(user);
    await user.click(screen.getByRole("button", { name: "Move the view right" }));
    expect(calls.find((call) => call.route === "POST /api/views/v1/move")!.body).toEqual({ before: "v3" });
  });

  test("the last view moves left before the one before it", async () => {
    const last = await setup({ view: board, routes: { "POST /api/views/v2/move": () => new Response(null, { status: 204 }) } });
    await openMenu(last.user);
    expect(screen.getByRole("button", { name: "Move the view right" })).toBeDisabled();
    await last.user.click(screen.getByRole("button", { name: "Move the view left" }));
    expect(last.calls.find((call) => call.route === "POST /api/views/v2/move")!.body).toEqual({ before: "v1" });
  });

  test("a view is removed after a question, and the table opens its first view", async () => {
    const { user, calls } = await setup({ routes: { "DELETE /api/views/v2": () => new Response(null, { status: 204 }) }, view: board });
    await openMenu(user);
    await user.click(screen.getByRole("button", { name: "Remove this view" }));
    await user.click(screen.getByRole("button", { name: "Remove the view" }));
    await vi.waitFor(() => expect(router.replace).toHaveBeenCalledWith("/tables/b1?table=t1"));
    expect(calls.some((call) => call.route === "DELETE /api/views/v2")).toBe(true);
  });

  test("the only view cannot be removed", async () => {
    const { user } = await setup({ views: [grid] });
    await openMenu(user);
    expect(screen.getByRole("button", { name: "Remove this view" })).toBeDisabled();
  });

  test("a removal the server refuses does not move the page", async () => {
    const { user, calls } = await setup({ view: board, routes: { "DELETE /api/views/v2": () => json({ detail: "No." }, 409) } });
    await openMenu(user);
    await user.click(screen.getByRole("button", { name: "Remove this view" }));
    await user.click(screen.getByRole("button", { name: "Remove the view" }));
    await vi.waitFor(() => expect(calls.some((call) => call.route === "DELETE /api/views/v2")).toBe(true));
    await new Promise((done) => setTimeout(done, 0));
    expect(router.replace).not.toHaveBeenCalled();
  });
});

describe("the columns of the view", () => {
  test("a column is hidden and shown again, and the name column cannot be hidden", async () => {
    const hiding = await setup({ view: { ...grid, options: { hidden: ["a1"] } } });
    await openMenu(hiding.user, "Columns");
    expect(screen.getByRole("checkbox", { name: "Name" })).toBeDisabled();
    await hiding.user.click(screen.getByRole("checkbox", { name: "Amount" }));
    expect(hiding.act).toHaveBeenCalledWith(expect.any(Function), "Showed Amount.");
    expect(hiding.calls.find((call) => call.route === "POST /api/views/v1")!.body).toEqual({ options: { hidden: [] } });
  });

  test("a column is hidden, keeping the other options", async () => {
    const { user, calls, act } = await setup({ view: { ...grid, options: { widths: { d1: 200 } } } });
    await openMenu(user, "Columns");
    await user.click(screen.getByRole("checkbox", { name: "Due" }));
    expect(act).toHaveBeenCalledWith(expect.any(Function), "Hid Due.");
    expect(calls.find((call) => call.route === "POST /api/views/v1")!.body).toEqual({ options: { widths: { d1: 200 }, hidden: ["d1"] } });
  });

  test("a column moves down, and the name and the last column cannot move past their places", async () => {
    const { user, calls } = await setup();
    await openMenu(user, "Columns");
    expect(screen.getByRole("button", { name: "Move Amount up" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "Move Notes down" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "Move Files down" })).toBeEnabled();
    expect(screen.getByRole("button", { name: "Move Name down" })).toBeDisabled();
    await user.click(screen.getByRole("button", { name: "Move Amount down" }));
    expect(calls.find((call) => call.route === "POST /api/views/v1")!.body).toEqual({ options: { order: ["n1", "d1", "a1", "s1", "f1", "l1"] } });
  });

  test("a column moves up, past the one above it", async () => {
    const { user, calls } = await setup();
    await openMenu(user, "Columns");
    await user.click(screen.getByRole("button", { name: "Move Status up" }));
    expect(calls.find((call) => call.route === "POST /api/views/v1")!.body).toEqual({ options: { order: ["n1", "a1", "s1", "d1", "f1", "l1"] } });
  });
});

describe("a grid's grouping and height", () => {
  test("rows are grouped by a column, and grouping stops with the empty choice", async () => {
    const { user, calls, act } = await setup({ view: { ...grid, options: { group: "s1" } } });
    await openMenu(user);
    expect(screen.getByRole("combobox", { name: "Group rows by" })).toHaveValue("s1");
    await user.selectOptions(screen.getByRole("combobox", { name: "Group rows by" }), "d1");
    expect(act).toHaveBeenCalledWith(expect.any(Function), "Grouped the rows.");
    expect(calls.find((call) => call.route === "POST /api/views/v1")!.body).toEqual({ options: { group: "d1" } });
    await user.selectOptions(screen.getByRole("combobox", { name: "Group rows by" }), "");
    expect(act).toHaveBeenLastCalledWith(expect.any(Function), "Stopped grouping.");
    expect(calls.filter((call) => call.route === "POST /api/views/v1")[1].body).toEqual({ options: {} });
  });

  test("the row height is changed, and medium is the default", async () => {
    const { user, calls, act } = await setup();
    await openMenu(user);
    expect(screen.getByRole("combobox", { name: "Row height" })).toHaveValue("medium");
    await user.selectOptions(screen.getByRole("combobox", { name: "Row height" }), "tall");
    expect(act).toHaveBeenCalledWith(expect.any(Function), "Changed the row height.");
    expect(calls.find((call) => call.route === "POST /api/views/v1")!.body).toEqual({ options: { height: "tall" } });
  });

  test("a board has no grouping or height of its own", async () => {
    const { user } = await setup({ view: board });
    await openMenu(user);
    expect(screen.queryByRole("combobox", { name: "Group rows by" })).not.toBeInTheDocument();
    expect(screen.queryByRole("combobox", { name: "Row height" })).not.toBeInTheDocument();
  });
});

describe("a new view", () => {
  test("a grid needs nothing more than its name", async () => {
    const { user, calls } = await setup({ routes: { "POST /api/tables/t1/views": () => json({ id: "v4", title: "Plain", kind: "grid", options: {}, shared: null }, 201) } });
    await openMenu(user);
    await user.type(screen.getByRole("textbox", { name: "Name of the new view" }), "Plain");
    await user.click(screen.getByRole("button", { name: "Add the view" }));
    await vi.waitFor(() => expect(calls.some((call) => call.route === "POST /api/tables/t1/views")).toBe(true));
    expect(calls.find((call) => call.route === "POST /api/tables/t1/views")!.body).toEqual({ title: "Plain", kind: "grid", options: {} });
  });

  test("a board is made with its choice column, and the page opens it", async () => {
    const { user, calls } = await setup({ routes: { "POST /api/tables/t1/views": () => json({ id: "v7", title: "Late", kind: "board", options: { by: "s1" }, shared: null }, 201) } });
    await openMenu(user);
    const submit = screen.getByRole("button", { name: "Add the view" });
    expect(submit).toBeDisabled();
    await user.type(screen.getByRole("textbox", { name: "Name of the new view" }), "Late");
    await user.selectOptions(screen.getByRole("combobox", { name: "Kind" }), "board");
    await user.selectOptions(screen.getByRole("combobox", { name: "Card column" }), "s1");
    await user.click(screen.getByRole("button", { name: "Add the view" }));
    await vi.waitFor(() => expect(router.push).toHaveBeenCalledWith("/tables/b1?table=t1&view=v7"));
    expect(calls.find((call) => call.route === "POST /api/tables/t1/views")!.body).toEqual({ title: "Late", kind: "board", options: { by: "s1" } });
  });

  test("a calendar takes a date and an optional end", async () => {
    const { user, calls } = await setup({ routes: { "POST /api/tables/t1/views": () => json({ id: "v8", title: "Days", kind: "calendar", options: {}, shared: null }, 201) } });
    await openMenu(user);
    await user.type(screen.getByRole("textbox", { name: "Name of the new view" }), "Days");
    await user.selectOptions(screen.getByRole("combobox", { name: "Kind" }), "calendar");
    await user.selectOptions(screen.getByRole("combobox", { name: "Date" }), "d1");
    await user.selectOptions(screen.getByRole("combobox", { name: "End (optional)" }), "d1");
    await user.click(screen.getByRole("button", { name: "Add the view" }));
    await vi.waitFor(() => expect(calls.some((call) => call.route === "POST /api/tables/t1/views")).toBe(true));
    expect(calls.find((call) => call.route === "POST /api/tables/t1/views")!.body).toEqual({ title: "Days", kind: "calendar", options: { date: "d1", end: "d1" } });
  });

  test("a gallery takes its picture column", async () => {
    const { user, calls } = await setup({ routes: { "POST /api/tables/t1/views": () => json({ id: "v5", title: "Pics", kind: "gallery", options: {}, shared: null }, 201) } });
    await openMenu(user);
    await user.type(screen.getByRole("textbox", { name: "Name of the new view" }), "Pics");
    await user.selectOptions(screen.getByRole("combobox", { name: "Kind" }), "gallery");
    await user.selectOptions(screen.getByRole("combobox", { name: "Picture" }), "f1");
    await user.click(screen.getByRole("button", { name: "Add the view" }));
    await vi.waitFor(() => expect(calls.some((call) => call.route === "POST /api/tables/t1/views")).toBe(true));
    expect(calls.find((call) => call.route === "POST /api/tables/t1/views")!.body).toEqual({ title: "Pics", kind: "gallery", options: { cover: "f1" } });
  });

  test("a chart of a sum takes a number column, and a date grouping waits for its step", async () => {
    const { user, calls } = await setup({ routes: { "POST /api/tables/t1/views": () => json({ id: "v6", title: "Totals", kind: "chart", options: {}, shared: null }, 201) } });
    await openMenu(user);
    await user.type(screen.getByRole("textbox", { name: "Name of the new view" }), "Totals");
    await user.selectOptions(screen.getByRole("combobox", { name: "Kind" }), "chart");
    expect(screen.queryByRole("combobox", { name: "Measured column" })).not.toBeInTheDocument();
    await user.selectOptions(screen.getByRole("combobox", { name: "Measure" }), "sum");
    await user.selectOptions(screen.getByRole("combobox", { name: "Measured column" }), "a1");
    await user.selectOptions(screen.getByRole("combobox", { name: "Group by (optional)" }), "d1");
    expect(screen.getByRole("button", { name: "Add the view" })).toBeDisabled();
    await user.selectOptions(screen.getByRole("combobox", { name: "Step for dates" }), "month");
    await user.click(screen.getByRole("button", { name: "Add the view" }));
    await vi.waitFor(() => expect(calls.some((call) => call.route === "POST /api/tables/t1/views")).toBe(true));
    expect(calls.find((call) => call.route === "POST /api/tables/t1/views")!.body).toEqual({
      title: "Totals",
      kind: "chart",
      options: { chart: "bar", measure: "sum", column: "a1", by: "d1", step: "month" },
    });
  });

  test("a chart takes its shape, and a column to split it by", async () => {
    const { user, calls } = await setup({ routes: { "POST /api/tables/t1/views": () => json({ id: "v9", title: "Split", kind: "chart", options: {}, shared: null }, 201) } });
    await openMenu(user);
    await user.type(screen.getByRole("textbox", { name: "Name of the new view" }), "Split");
    await user.selectOptions(screen.getByRole("combobox", { name: "Kind" }), "chart");
    await user.selectOptions(screen.getByRole("combobox", { name: "Chart" }), "pie");
    await user.selectOptions(screen.getByRole("combobox", { name: "Split by (optional)" }), "s1");
    await user.click(screen.getByRole("button", { name: "Add the view" }));
    await vi.waitFor(() => expect(calls.some((call) => call.route === "POST /api/tables/t1/views")).toBe(true));
    expect(calls.find((call) => call.route === "POST /api/tables/t1/views")!.body).toEqual({ title: "Split", kind: "chart", options: { chart: "pie", measure: "count", split: "s1" } });
  });
});

describe("the settings panels", () => {
  test("Columns and More close with their Close button", async () => {
    const { user } = await setup();
    await openMenu(user, "Columns");
    expect(screen.getByRole("checkbox", { name: "Amount" })).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Close" }));
    expect(screen.queryByRole("checkbox", { name: "Amount" })).toBeNull();

    await openMenu(user);
    expect(screen.getByRole("textbox", { name: "View name" })).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Close" }));
    expect(screen.queryByRole("textbox", { name: "View name" })).toBeNull();
  });
});
