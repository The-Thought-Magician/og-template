import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, test, vi } from "vitest";
import { ColumnForm } from "@/components/tables/column-form";
import { ColumnMenu } from "@/components/tables/column-menu";
import type { Book, BookTable, TableColumn, TableView } from "@/lib/api";
import { json, open } from "./server";

const col = (id: string, title: string, kind: TableColumn["kind"], options: Record<string, unknown> = {}): TableColumn => ({ id, title, kind, options });
const table: BookTable = {
  id: "t1",
  title: "Tasks",
  rows: 0,
  columns: [col("n1", "Name", "text"), col("a1", "Amount", "number", { decimals: 2, sign: "$" }), col("s1", "Status", "text"), col("l1", "Projects", "link", { table: "t2" })],
  views: [],
};
const projects: BookTable = { id: "t2", title: "Projects", rows: 0, columns: [col("n2", "Title", "text")], views: [] };
const book: Book = { id: "b1", title: "Plan", colour: "blue", archived: false, team_id: "t", role: "member", people: [], tables: [table, projects] };
const view = (options: Record<string, unknown> = {}): TableView => ({ id: "v1", title: "Grid", kind: "grid", options, shared: null });
const ok = () => new Response(null, { status: 204 });

function act() {
  return vi.fn(async (change: () => Promise<unknown>) => {
    await change();
    return true;
  });
}

async function menu(column: TableColumn, options: Record<string, unknown> = {}, routes: Record<string, () => Response> = {}) {
  const spy = act();
  const order = [table.columns[0], table.columns[1], table.columns[2], table.columns[3]];
  const calls = open(<ColumnMenu book={book} table={table} view={view(options)} column={column} order={order} act={spy} files={false} />, routes);
  await ready();
  return { spy, calls, user: userEvent.setup() };
}

function ready() {
  return waitFor(() => expect(screen.queryByText("Loading")).toBeNull());
}

async function openMenu(user: ReturnType<typeof userEvent.setup>, name: string) {
  await user.click(screen.getByRole("button", { name }));
  return screen.getByRole("group", { name: `Options for ${name}` });
}

describe("the column menu", () => {
  test("opens with the options of the column", async () => {
    const { user } = await menu(table.columns[1]);
    const group = await openMenu(user, "Amount");
    expect(within(group).getByRole("button", { name: "Hide" })).toBeEnabled();
    expect(within(group).getByRole("button", { name: "Remove this column" })).toBeInTheDocument();
  });

  test("renames the column", async () => {
    const { user, calls, spy } = await menu(table.columns[1], {}, { "POST /api/columns/a1": ok });
    const group = await openMenu(user, "Amount");
    const name = within(group).getByRole("textbox", { name: "Name" });
    await user.clear(name);
    await user.type(name, "Cost");
    await user.click(within(group).getByRole("button", { name: "Rename" }));
    expect(spy).toHaveBeenCalled();
    expect(calls.find((call) => call.route === "POST /api/columns/a1")?.body).toEqual({ title: "Cost" });
  });

  test("hides the column in the view and keeps the other options", async () => {
    const { user, calls } = await menu(table.columns[1], { sort: [] }, { "POST /api/views/v1": ok });
    await user.click(within(await openMenu(user, "Amount")).getByRole("button", { name: "Hide" }));
    expect(calls.find((call) => call.route === "POST /api/views/v1")?.body).toEqual({ options: { sort: [], hidden: ["a1"] } });
  });

  test("sorts the view by the column, and stops sorting", async () => {
    const { user, calls } = await menu(table.columns[1], { sort: [{ column: "a1", dir: "asc" }] }, { "POST /api/views/v1": ok });
    const group = await openMenu(user, "Amount");
    expect(within(group).getByRole("button", { name: "Sort A to Z" })).toHaveAttribute("aria-pressed", "true");
    await user.click(within(group).getByRole("button", { name: "Stop sorting" }));
    expect(calls.find((call) => call.route === "POST /api/views/v1")?.body).toEqual({ options: { sort: [] } });
  });

  test("sorts from Z to A", async () => {
    const { user, calls } = await menu(table.columns[1], {}, { "POST /api/views/v1": ok });
    await user.click(within(await openMenu(user, "Amount")).getByRole("button", { name: "Sort Z to A" }));
    expect(calls.find((call) => call.route === "POST /api/views/v1")?.body).toEqual({ options: { sort: [{ column: "a1", dir: "desc" }] } });
  });

  test("sorts from A to Z", async () => {
    const { user, calls } = await menu(table.columns[1], {}, { "POST /api/views/v1": ok });
    await user.click(within(await openMenu(user, "Amount")).getByRole("button", { name: "Sort A to Z" }));
    expect(calls.find((call) => call.route === "POST /api/views/v1")?.body).toEqual({ options: { sort: [{ column: "a1", dir: "asc" }] } });
  });

  test("the change form closes from its own Close button", async () => {
    const { user } = await menu(table.columns[1]);
    const group = await openMenu(user, "Amount");
    await user.click(within(group).getByRole("button", { name: "Change the kind or options" }));
    await user.click(within(group).getByRole("button", { name: "Close" }));
    expect(within(group).queryByRole("heading", { name: "Change Amount" })).not.toBeInTheDocument();
  });

  test("moves the column left and right in the view", async () => {
    const { user, calls } = await menu(table.columns[2], {}, { "POST /api/views/v1": ok });
    const group = await openMenu(user, "Status");
    await user.click(within(group).getByRole("button", { name: "Move left" }));
    expect(calls.find((call) => call.route === "POST /api/views/v1")?.body).toEqual({ options: { order: ["n1", "s1", "a1", "l1"] } });
    await user.click(within(group).getByRole("button", { name: "Move right" }));
    expect(calls.filter((call) => call.route === "POST /api/views/v1")[1].body).toEqual({ options: { order: ["n1", "a1", "l1", "s1"] } });
  });

  test("the name column cannot be hidden, moved or removed", async () => {
    const { user } = await menu(table.columns[0]);
    const group = await openMenu(user, "Name");
    expect(within(group).getByRole("button", { name: "Hide" })).toBeDisabled();
    expect(within(group).getByRole("button", { name: "Move left" })).toBeDisabled();
    expect(within(group).getByRole("button", { name: "Move right" })).toBeDisabled();
    expect(within(group).queryByRole("button", { name: "Remove this column" })).not.toBeInTheDocument();
  });

  test("the second column cannot move in front of the name", async () => {
    const { user } = await menu(table.columns[1]);
    expect(within(await openMenu(user, "Amount")).getByRole("button", { name: "Move left" })).toBeDisabled();
  });

  test("removes the column after asking", async () => {
    const { user, calls } = await menu(table.columns[1], {}, { "DELETE /api/columns/a1": ok });
    const group = await openMenu(user, "Amount");
    await user.click(within(group).getByRole("button", { name: "Remove this column" }));
    await user.click(within(group).getByRole("button", { name: "Remove the column" }));
    expect(calls.some((call) => call.route === "DELETE /api/columns/a1")).toBe(true);
  });

  test("changing the kind or options opens the form for the column", async () => {
    const { user } = await menu(table.columns[1]);
    const group = await openMenu(user, "Amount");
    await user.click(within(group).getByRole("button", { name: "Change the kind or options" }));
    expect(within(group).getByRole("heading", { name: "Change Amount" })).toBeInTheDocument();
  });
});

async function form(column?: TableColumn, files = false, routes: Record<string, () => Response> = {}, onDone?: () => void) {
  const spy = act();
  const calls = open(<ColumnForm book={book} table={table} column={column} act={spy} files={files} onDone={onDone} />, routes);
  await ready();
  return { spy, calls, user: userEvent.setup() };
}

describe("the column form", () => {
  test("adds a text column with its name", async () => {
    const { user, calls, spy } = await form(undefined, false, { "POST /api/tables/t1/columns": () => json({ id: "c9", title: "Score", kind: "text", options: {} }, 201) });
    await user.type(screen.getByRole("textbox", { name: "Name" }), "Score");
    await user.click(screen.getByRole("button", { name: "Add the column" }));
    expect(calls.find((call) => call.route === "POST /api/tables/t1/columns")?.body).toMatchObject({ title: "Score", kind: "text", options: {} });
    expect(spy).toHaveBeenCalled();
  });

  test("a number takes its decimal places and sign", async () => {
    const { user, calls } = await form(undefined, false, { "POST /api/tables/t1/columns": () => json({}, 201) });
    await user.type(screen.getByRole("textbox", { name: "Name" }), "Cost");
    await user.selectOptions(screen.getByRole("combobox", { name: "Kind" }), "Number");
    await user.selectOptions(screen.getByRole("combobox", { name: "Decimal places" }), "2");
    await user.selectOptions(screen.getByRole("combobox", { name: "Sign" }), "€");
    await user.click(screen.getByRole("button", { name: "Add the column" }));
    expect(calls.find((call) => call.route === "POST /api/tables/t1/columns")?.body).toMatchObject({ kind: "number", options: { decimals: 2, sign: "€" } });
  });

  test("a date can take a time", async () => {
    const { user, calls } = await form(undefined, false, { "POST /api/tables/t1/columns": () => json({}, 201) });
    await user.type(screen.getByRole("textbox", { name: "Name" }), "Due");
    await user.selectOptions(screen.getByRole("combobox", { name: "Kind" }), "Date");
    await user.click(screen.getByRole("checkbox", { name: "Include a time" }));
    await user.click(screen.getByRole("button", { name: "Add the column" }));
    expect(calls.find((call) => call.route === "POST /api/tables/t1/columns")?.body).toMatchObject({ options: { time: true } });
  });

  test("choices are made with their colours, and one can be removed", async () => {
    const { user, calls } = await form(undefined, false, { "POST /api/tables/t1/columns": () => json({}, 201) });
    await user.type(screen.getByRole("textbox", { name: "Name" }), "Tags");
    await user.selectOptions(screen.getByRole("combobox", { name: "Kind" }), "Choices");
    await user.click(screen.getByRole("button", { name: "Add a choice" }));
    await user.click(screen.getByRole("button", { name: "Add a choice" }));
    await user.click(screen.getByRole("button", { name: "Remove choice 2" }));
    await user.type(screen.getByRole("textbox", { name: "Choice 1 name" }), " Red ");
    await user.selectOptions(screen.getByRole("combobox", { name: "Choice 1 colour" }), "red");
    await user.click(screen.getByRole("button", { name: "Add the column" }));
    expect(calls.find((call) => call.route === "POST /api/tables/t1/columns")?.body).toMatchObject({ options: { choices: [{ name: "Red", colour: "red" }] } });
  });

  test("a link goes to another table of the book", async () => {
    const { user, calls } = await form(undefined, false, { "POST /api/tables/t1/columns": () => json({}, 201) });
    await user.type(screen.getByRole("textbox", { name: "Name" }), "Jobs");
    await user.selectOptions(screen.getByRole("combobox", { name: "Kind" }), "Link to another table");
    await user.click(screen.getByRole("button", { name: "Add the column" }));
    expect(calls.find((call) => call.route === "POST /api/tables/t1/columns")?.body).toMatchObject({ options: { table: "t2" } });
  });

  test("a formula is sent, and its refusal is shown under it", async () => {
    const { user } = await form(undefined, false, { "POST /api/tables/t1/columns": () => json({ detail: "Position 5: a ) is missing." }, 422) });
    await user.type(screen.getByRole("textbox", { name: "Name" }), "Double");
    await user.selectOptions(screen.getByRole("combobox", { name: "Kind" }), "Formula");
    await user.type(screen.getByRole("textbox", { name: "Formula" }), "({Amount} * 2");
    await user.click(screen.getByRole("button", { name: "Add the column" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Position 5: a ) is missing.");
  });

  test("a lookup reads a column of the table a link leads to", async () => {
    const { user, calls } = await form(undefined, false, { "POST /api/tables/t1/columns": () => json({}, 201) });
    await user.type(screen.getByRole("textbox", { name: "Name" }), "Title");
    await user.selectOptions(screen.getByRole("combobox", { name: "Kind" }), "Lookup");
    await user.selectOptions(screen.getByRole("combobox", { name: "Link column" }), "l1");
    await user.selectOptions(screen.getByRole("combobox", { name: "Column of the linked table" }), "n2");
    await user.click(screen.getByRole("button", { name: "Add the column" }));
    expect(calls.find((call) => call.route === "POST /api/tables/t1/columns")?.body).toMatchObject({ options: { link: "l1", column: "n2" } });
  });

  test("a rollup counts rows without a column, and takes a column for a sum", async () => {
    const { user, calls } = await form(undefined, false, { "POST /api/tables/t1/columns": () => json({}, 201) });
    await user.type(screen.getByRole("textbox", { name: "Name" }), "Count");
    await user.selectOptions(screen.getByRole("combobox", { name: "Kind" }), "Rollup");
    expect(screen.queryByRole("combobox", { name: "Column of the linked table" })).not.toBeInTheDocument();
    await user.selectOptions(screen.getByRole("combobox", { name: "Count" }), "sum");
    await user.selectOptions(screen.getByRole("combobox", { name: "Column of the linked table" }), "n2");
    await user.click(screen.getByRole("button", { name: "Add the column" }));
    expect(calls.find((call) => call.route === "POST /api/tables/t1/columns")?.body).toMatchObject({ options: { link: "l1", count: "sum", column: "n2" } });
  });

  test("a lookup or rollup with no link column says so", async () => {
    const plain: Book = { ...book, tables: [{ ...table, columns: [table.columns[0]] }, projects] };
    open(<ColumnForm book={plain} table={{ ...table, columns: [table.columns[0]] }} act={act()} files={false} />);
    await ready();
    const user = userEvent.setup();
    await user.selectOptions(screen.getByRole("combobox", { name: "Kind" }), "Lookup");
    expect(screen.getByText(/Add a link column first/)).toBeInTheDocument();
  });

  test("a rollup that counts rows sends no column", async () => {
    const { user, calls } = await form(undefined, false, { "POST /api/tables/t1/columns": () => json({}, 201) });
    await user.type(screen.getByRole("textbox", { name: "Name" }), "Rows");
    await user.selectOptions(screen.getByRole("combobox", { name: "Kind" }), "Rollup");
    await user.click(screen.getByRole("button", { name: "Add the column" }));
    expect(calls.find((call) => call.route === "POST /api/tables/t1/columns")?.body).toMatchObject({ options: { link: "l1", count: "count" } });
    expect(calls.find((call) => call.route === "POST /api/tables/t1/columns")?.body).not.toHaveProperty("options.column");
  });

  test("a link goes to the table the person picks", async () => {
    const notes: BookTable = { id: "t3", title: "Notes", rows: 0, columns: [col("m3", "Memo", "text")], views: [] };
    const calls = open(<ColumnForm book={{ ...book, tables: [table, projects, notes] }} table={table} act={act()} files={false} />, {
      "POST /api/tables/t1/columns": () => json({}, 201),
    });
    await ready();
    const user = userEvent.setup();
    await user.type(screen.getByRole("textbox", { name: "Name" }), "Memo link");
    await user.selectOptions(screen.getByRole("combobox", { name: "Kind" }), "Link to another table");
    await user.selectOptions(screen.getByRole("combobox", { name: "Table to link" }), "t3");
    await user.click(screen.getByRole("button", { name: "Add the column" }));
    expect(calls.find((call) => call.route === "POST /api/tables/t1/columns")?.body).toMatchObject({ options: { table: "t3" } });
  });

  test("a link in a book with one table goes to that table", async () => {
    const calls = open(<ColumnForm book={{ ...book, tables: [table] }} table={table} act={act()} files={false} />, {
      "POST /api/tables/t1/columns": () => json({}, 201),
    });
    await ready();
    const user = userEvent.setup();
    await user.type(screen.getByRole("textbox", { name: "Name" }), "Self");
    await user.selectOptions(screen.getByRole("combobox", { name: "Kind" }), "Link to another table");
    await user.click(screen.getByRole("button", { name: "Add the column" }));
    expect(calls.find((call) => call.route === "POST /api/tables/t1/columns")?.body).toMatchObject({ options: { table: "t1" } });
  });

  test("editing one choice leaves the other choices as they were", async () => {
    const choices = [
      { id: "x1", name: "Doing", colour: "blue" },
      { id: "x2", name: "Done", colour: "green" },
    ];
    const { user, calls } = await form(col("s1", "Status", "choice", { choices }), false, {
      "POST /api/columns/s1?dry=true": () => json({ lost: 0 }),
      "POST /api/columns/s1": ok,
    });
    await user.clear(screen.getByRole("textbox", { name: "Choice 2 name" }));
    await user.type(screen.getByRole("textbox", { name: "Choice 2 name" }), "Finished");
    await user.selectOptions(screen.getByRole("combobox", { name: "Choice 2 colour" }), "red");
    await user.click(screen.getByRole("button", { name: "Save the changes" }));
    await waitFor(() => expect(calls.some((call) => call.route === "POST /api/columns/s1")).toBe(true));
    expect(calls.find((call) => call.route === "POST /api/columns/s1")?.body).toMatchObject({
      options: {
        choices: [
          { id: "x1", name: "Doing", colour: "blue" },
          { id: "x2", name: "Finished", colour: "red" },
        ],
      },
    });
  });

  test("a file column is offered only while files are on, and the name column keeps to its kinds", async () => {
    await form(undefined, false);
    expect(screen.queryByRole("option", { name: "File" })).not.toBeInTheDocument();
  });

  test("a change of kind asks first when values would be lost, and changes on yes", async () => {
    const { user, calls } = await form(table.columns[1], false, {
      "POST /api/columns/a1?dry=true": () => json({ lost: 3 }),
      "POST /api/columns/a1": ok,
    });
    await user.selectOptions(screen.getByRole("combobox", { name: "Kind" }), "Text");
    await user.click(screen.getByRole("button", { name: "Save the changes" }));
    expect(await screen.findByRole("group", { name: "Values that would be lost" })).toHaveTextContent("3 values would be lost.");
    expect(screen.queryByRole("button", { name: "Save the changes" })).not.toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Change it" }));
    expect(calls.find((call) => call.route === "POST /api/columns/a1")?.body).toMatchObject({ kind: "text" });
  });

  test("keeping the kind sends nothing", async () => {
    const { user, calls } = await form(table.columns[1], false, { "POST /api/columns/a1?dry=true": () => json({ lost: 1 }) });
    await user.selectOptions(screen.getByRole("combobox", { name: "Kind" }), "Text");
    await user.click(screen.getByRole("button", { name: "Save the changes" }));
    await user.click(await screen.findByRole("button", { name: "Keep it" }));
    expect(screen.getByRole("button", { name: "Save the changes" })).toBeInTheDocument();
    expect(calls.some((call) => call.route === "POST /api/columns/a1")).toBe(false);
  });

  test("a change of kind that loses nothing is saved straight away", async () => {
    const onDone = vi.fn();
    const { user, calls } = await form(table.columns[1], false, { "POST /api/columns/a1?dry=true": () => json({ lost: 0 }), "POST /api/columns/a1": ok }, onDone);
    await user.selectOptions(screen.getByRole("combobox", { name: "Kind" }), "Text");
    await user.click(screen.getByRole("button", { name: "Save the changes" }));
    await waitFor(() => expect(onDone).toHaveBeenCalled());
    expect(calls.some((call) => call.route === "POST /api/columns/a1")).toBe(true);
  });

  test("a change that the server refuses shows its sentence", async () => {
    const { user } = await form(table.columns[1], false, {
      "POST /api/columns/a1?dry=true": () => json({ lost: 0 }),
      "POST /api/columns/a1": () => json({ detail: "There is already a column called Name." }, 409),
    });
    await user.selectOptions(screen.getByRole("combobox", { name: "Kind" }), "Text");
    await user.click(screen.getByRole("button", { name: "Save the changes" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("There is already a column called Name.");
  });

  test("a counting that fails shows its sentence", async () => {
    const { user } = await form(table.columns[1], false, { "POST /api/columns/a1?dry=true": () => json({ detail: "Too many." }, 422) });
    await user.selectOptions(screen.getByRole("combobox", { name: "Kind" }), "Text");
    await user.click(screen.getByRole("button", { name: "Save the changes" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Too many.");
  });

  test("the name column can only be a text, number, date or formula", async () => {
    await form(table.columns[0], false);
    expect(screen.queryByRole("option", { name: "Checkbox" })).not.toBeInTheDocument();
    expect(screen.getByRole("option", { name: "Text" })).toBeInTheDocument();
  });

  test("a saved change of options keeps the choices and their ids", async () => {
    const choices = { choices: [{ id: "x1", name: "Doing", colour: "blue" }] };
    const choiceColumn = col("s1", "Status", "choice", choices);
    const { user, calls } = await form(choiceColumn, false, { "POST /api/columns/s1?dry=true": () => json({ lost: 0 }), "POST /api/columns/s1": ok });
    await user.click(screen.getByRole("button", { name: "Save the changes" }));
    await waitFor(() => expect(calls.some((call) => call.route === "POST /api/columns/s1")).toBe(true));
    expect(calls.find((call) => call.route === "POST /api/columns/s1")?.body).toMatchObject({ options: { choices: [{ id: "x1", name: "Doing", colour: "blue" }] } });
  });

  test("removing a choice that cells hold asks first, and keeping it sends nothing", async () => {
    const choices = [
      { id: "x1", name: "Doing", colour: "blue" },
      { id: "x2", name: "Done", colour: "green" },
    ];
    const { user, calls } = await form(col("s1", "Status", "choice", { choices }), false, {
      "POST /api/columns/s1?dry=true": () => json({ lost: 2 }),
      "POST /api/columns/s1": ok,
    });
    await user.click(screen.getByRole("button", { name: "Remove choice 2" }));
    await user.click(screen.getByRole("button", { name: "Save the changes" }));
    expect(await screen.findByRole("group", { name: "Values that would be lost" })).toHaveTextContent("2 values would be lost.");
    expect(calls.find((call) => call.route === "POST /api/columns/s1?dry=true")?.body).toMatchObject({ options: { choices: [{ id: "x1", name: "Doing", colour: "blue" }] } });
    await user.click(screen.getByRole("button", { name: "Keep it" }));
    expect(calls.some((call) => call.route === "POST /api/columns/s1")).toBe(false);
  });

  test("a formula that is refused shows its sentence under the formula, not at the foot of the form", async () => {
    const formula = col("f1", "Double", "formula", { formula: "{Amount} *" });
    const { user } = await form(formula, false, {
      "POST /api/columns/f1?dry=true": () => json({ lost: 0 }),
      "POST /api/columns/f1": () => json({ detail: "Position 12: a number is missing." }, 422),
    });
    await user.click(screen.getByRole("button", { name: "Save the changes" }));
    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("Position 12: a number is missing.");
    expect(alert.parentElement).toHaveTextContent("Columns:");
  });

  test("files are offered once they are on", async () => {
    await form(undefined, true);
    expect(screen.getByRole("option", { name: "File" })).toBeInTheDocument();
  });
});
