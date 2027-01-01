import { fireEvent, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, test, vi } from "vitest";
import { FilterBar } from "@/components/tables/filter-bar";
import type { Book, BookTable, TableColumn, TableView } from "@/lib/api";
import { type Draft, EMPTY_DRAFT, type Group, type Sort } from "@/lib/table-filter";
import { contextOf } from "@/lib/tables";
import { config, json, open } from "./server";

const col = (id: string, title: string, kind: TableColumn["kind"], options: Record<string, unknown> = {}): TableColumn => ({ id, title, kind, options });
const choices = [
  { id: "x1", name: "Doing", colour: "blue" },
  { id: "x2", name: "Done", colour: "green" },
];
const columns = [
  col("n1", "Name", "text"),
  col("a1", "Amount", "number", { decimals: 2 }),
  col("d1", "Due", "date", { time: false }),
  col("s1", "Status", "choice", { choices }),
  col("tg", "Tags", "choices", { choices }),
  col("p1", "Owner", "person"),
  col("k1", "Ticked", "checkbox"),
  col("f1", "Files", "file"),
  col("l1", "Projects", "link", { table: "t2" }),
  col("cb", "Made by", "created_by"),
];
const table: BookTable = { id: "t1", title: "Tasks", rows: 0, columns, views: [] };
const projects: BookTable = { id: "t2", title: "Projects", rows: 1, columns: [col("n2", "Title", "text")], views: [] };
const book: Book = {
  id: "b1",
  title: "Plan",
  colour: "blue",
  archived: false,
  team_id: "t",
  role: "member",
  people: [
    { user_id: "u1", name: "Ada", email: "ada@example.com", role: "owner" },
    { user_id: "u2", name: null, email: "bob@example.com", role: "member" },
  ],
  tables: [table, projects],
};
const view: TableView = { id: "v1", title: "Grid", kind: "grid", options: {}, shared: null };
const ctx = contextOf(book, "UTC");
const cond = (column: string, op: string, value?: unknown) => ({ column, op, value });
const draft = (filter: Group, sort: Sort[] = []): Draft => ({ filter, sort });

afterEach(() => {
  vi.restoreAllMocks();
});

async function setup(options: { draft?: Draft; member?: boolean; search?: string; view?: TableView; routes?: Record<string, () => Response> } = {}) {
  const spies = { onDraft: vi.fn(), onSearch: vi.fn(), onSave: vi.fn() };
  const calls = open(
    <FilterBar book={book} table={table} view={options.view ?? view} ctx={ctx} member={options.member ?? true} draft={options.draft ?? EMPTY_DRAFT} search={options.search ?? ""} {...spies} />,
    { "GET /api/config": () => json(config), ...options.routes },
  );
  await screen.findByRole("button", { name: "Filter and sort" });
  return { ...spies, calls, user: userEvent.setup() };
}

/** Opens the panel with the filter and sort choices. */
async function openPanel(user: ReturnType<typeof userEvent.setup>) {
  await user.click(screen.getByRole("button", { name: "Filter and sort" }));
}

describe("the bar above the rows", () => {
  test("says nothing is saved when the draft differs, and Save and Put back act on it", async () => {
    const saved = draft({ all: [cond("n1", "is", "x")] });
    const { onSave, onDraft, user } = await setup({ draft: saved });
    expect(screen.getByText("Not saved")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Save the view" }));
    expect(onSave).toHaveBeenCalledWith(saved);
    await user.click(screen.getByRole("button", { name: "Put back" }));
    expect(onDraft).toHaveBeenCalledWith(EMPTY_DRAFT);
  });

  test("a viewer may filter, but has no Save", async () => {
    await setup({ draft: draft({ all: [cond("n1", "is", "x")] }), member: false });
    expect(screen.getByText("Not saved")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Save the view" })).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Put back" })).toBeInTheDocument();
  });

  test("says nothing about saving when the draft is the saved view", async () => {
    await setup({ draft: EMPTY_DRAFT });
    expect(screen.queryByText("Not saved")).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Clear" })).not.toBeInTheDocument();
  });

  test("Clear empties the draft and the search", async () => {
    const { onDraft, onSearch, user } = await setup({ draft: draft({ all: [cond("n1", "is", "x")] }) });
    await user.click(screen.getByRole("button", { name: "Clear" }));
    expect(onDraft).toHaveBeenCalledWith(EMPTY_DRAFT);
    expect(onSearch).toHaveBeenCalledWith("");
  });

  test("Clear is there for a search alone", async () => {
    const { onSearch, user } = await setup({ search: "Bob" });
    await user.click(screen.getByRole("button", { name: "Clear" }));
    expect(onSearch).toHaveBeenCalledWith("");
  });

  test("the search goes to the parent", async () => {
    const { onSearch } = await setup();
    fireEvent.change(screen.getByLabelText("Search this table"), { target: { value: "Bob" } });
    expect(onSearch).toHaveBeenCalledWith("Bob");
  });

  test("the search box shows its words in place of a label above it", async () => {
    await setup();
    const box = screen.getByRole("searchbox", { name: "Search this table" });
    expect(box).toHaveAttribute("placeholder", "Search this table");
    expect(screen.getByText("Search this table", { selector: "span" })).toHaveClass("sr-only");
  });

  test("the filter and sort panel opens and shuts with its Close button", async () => {
    const { user } = await setup();
    await openPanel(user);
    const panel = screen.getByRole("dialog", { name: "Filter and sort" });
    expect(within(panel).getByRole("group", { name: "Conditions" })).toBeInTheDocument();
    await user.click(within(panel).getByRole("button", { name: "Close" }));
    expect(screen.queryByRole("dialog", { name: "Filter and sort" })).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Filter and sort" })).toBeInTheDocument();
  });
});

describe("conditions", () => {
  test("a new condition is on the first column, with that column's first operator", async () => {
    const { onDraft, user } = await setup();
    await openPanel(user);
    await user.click(screen.getByRole("button", { name: "Add a condition" }));
    expect(onDraft).toHaveBeenCalledWith(draft({ all: [cond("n1", "is", "")] }));
  });

  test("a new column starts a fresh condition on it", async () => {
    const { onDraft, user } = await setup({ draft: draft({ all: [cond("n1", "is", "x")] }) });
    await openPanel(user);
    await user.selectOptions(screen.getByLabelText("Column"), "a1");
    expect(onDraft).toHaveBeenCalledWith(draft({ all: [cond("a1", "=", "")] }));
  });

  test("a new operator keeps the column and starts the value its operator takes", async () => {
    const { onDraft, user } = await setup({ draft: draft({ all: [cond("a1", "=", "3")] }) });
    await openPanel(user);
    await user.selectOptions(screen.getByLabelText("Operator"), "<");
    expect(onDraft).toHaveBeenCalledWith(draft({ all: [cond("a1", "<", "")] }));
  });

  test("a text value is typed into a box, and a number into a number box", async () => {
    const text = await setup({ draft: draft({ all: [cond("n1", "is", "")] }) });
    await openPanel(text.user);
    fireEvent.change(screen.getByLabelText("Value"), { target: { value: "Bob" } });
    expect(text.onDraft).toHaveBeenCalledWith(draft({ all: [cond("n1", "is", "Bob")] }));
  });

  test("a number is typed with a decimal keyboard", async () => {
    const { onDraft, user } = await setup({ draft: draft({ all: [cond("a1", "=", "")] }) });
    await openPanel(user);
    const box = screen.getByLabelText("Number");
    expect(box).toHaveAttribute("inputmode", "decimal");
    fireEvent.change(box, { target: { value: "12.5" } });
    expect(onDraft).toHaveBeenCalledWith(draft({ all: [cond("a1", "=", "12.5")] }));
  });

  test("a date takes a day, and a period when the operator is within", async () => {
    const { onDraft, user } = await setup({ draft: draft({ all: [cond("d1", "is", "")] }) });
    await openPanel(user);
    fireEvent.change(screen.getByLabelText("Day"), { target: { value: "2026-12-31" } });
    expect(onDraft).toHaveBeenCalledWith(draft({ all: [cond("d1", "is", "2026-12-31")] }));
    await user.selectOptions(screen.getByLabelText("Operator"), "within");
    expect(onDraft).toHaveBeenLastCalledWith(draft({ all: [cond("d1", "within", "today")] }));
  });

  test("a period is chosen by its word", async () => {
    const { onDraft, user } = await setup({ draft: draft({ all: [cond("d1", "within", "today")] }) });
    await openPanel(user);
    await user.selectOptions(screen.getByLabelText("Period"), "this_month");
    expect(onDraft).toHaveBeenCalledWith(draft({ all: [cond("d1", "within", "this_month")] }));
  });

  test("a tick box has no value to type", async () => {
    const { user } = await setup({ draft: draft({ all: [cond("k1", "is", true)] }) });
    await openPanel(user);
    expect(screen.queryByLabelText("Value")).not.toBeInTheDocument();
    expect(screen.getByRole("option", { name: "is ticked" })).toBeInTheDocument();
  });

  test("choices are ticked by their names, and unticked again", async () => {
    const ticked = await setup({ draft: draft({ all: [cond("s1", "any_of", ["x1"])] }) });
    await openPanel(ticked.user);
    await ticked.user.click(screen.getByRole("checkbox", { name: "Doing" }));
    expect(ticked.onDraft).toHaveBeenLastCalledWith(draft({ all: [cond("s1", "any_of", [])] }));
    await ticked.user.click(screen.getByRole("checkbox", { name: "Done" }));
    expect(ticked.onDraft).toHaveBeenLastCalledWith(draft({ all: [cond("s1", "any_of", ["x1", "x2"])] }));
  });

  test("a condition on who made a row offers the team's people", async () => {
    const { user } = await setup({ draft: draft({ all: [cond("cb", "any_of", [])] }) });
    await openPanel(user);
    expect(screen.getByRole("checkbox", { name: "Ada" })).toBeInTheDocument();
  });

  test("a member picks any person of the team", async () => {
    const { user } = await setup({ draft: draft({ all: [cond("p1", "any_of", [])] }) });
    await openPanel(user);
    expect(screen.getByRole("checkbox", { name: "Team member" })).toBeInTheDocument();
    expect(screen.getByRole("checkbox", { name: "Ada" })).toBeInTheDocument();
  });

  test("a viewer picks only oneself", async () => {
    const { user } = await setup({ draft: draft({ all: [cond("p1", "any_of", [])] }), member: false });
    await openPanel(user);
    expect(screen.getByRole("checkbox", { name: "Ada" })).toBeInTheDocument();
    expect(screen.queryByRole("checkbox", { name: "Team member" })).not.toBeInTheDocument();
  });

  test("a link picks rows of the linked table by a search, sent without a text when it is empty", async () => {
    const { onDraft, calls, user } = await setup({
      draft: draft({ all: [cond("l1", "any_of", [])] }),
      routes: { "POST /api/tables/t2/query": () => json({ rows: [{ id: "p1", cells: { n2: "Launch" } }], total: 1, next: null }) },
    });
    await openPanel(user);
    await user.click(screen.getByRole("button", { name: "Search" }));
    await screen.findByRole("checkbox", { name: "Launch" });
    expect(calls.find((call) => call.route === "POST /api/tables/t2/query")!.body).toEqual({ search: undefined, limit: 50, zone: "UTC" });
    await user.click(screen.getByRole("checkbox", { name: "Launch" }));
    expect(onDraft).toHaveBeenCalledWith(draft({ all: [cond("l1", "any_of", ["p1"])] }));
  });

  test("a link search that fails says so", async () => {
    const { user } = await setup({
      draft: draft({ all: [cond("l1", "any_of", [])] }),
      routes: { "POST /api/tables/t2/query": () => json({ detail: "No." }, 422) },
    });
    await openPanel(user);
    await user.type(screen.getByLabelText("Search Projects"), "Launch");
    await user.click(screen.getByRole("button", { name: "Search" }));
    expect(await screen.findByRole("alert")).toBeInTheDocument();
  });

  test("a row ticked before keeps its place when the search does not find it", async () => {
    const { user } = await setup({ draft: draft({ all: [cond("l1", "any_of", ["p9"])] }) });
    await openPanel(user);
    expect(screen.getByRole("checkbox", { name: "A linked row" })).toBeChecked();
  });

  test("a condition is removed by its own button", async () => {
    const { onDraft, user } = await setup({ draft: draft({ all: [cond("n1", "is", "x"), cond("a1", "=", "2")] }) });
    await openPanel(user);
    await user.click(screen.getByRole("button", { name: "Remove the condition on Name" }));
    expect(onDraft).toHaveBeenCalledWith(draft({ all: [cond("a1", "=", "2")] }));
  });
});

describe("groups", () => {
  test("two conditions can match all or any of them", async () => {
    const { onDraft, user } = await setup({ draft: draft({ all: [cond("n1", "is", "x"), cond("a1", "=", "2")] }) });
    await openPanel(user);
    await user.selectOptions(screen.getByLabelText("Match"), "any");
    expect(onDraft).toHaveBeenCalledWith(draft({ any: [cond("n1", "is", "x"), cond("a1", "=", "2")] }));
  });

  test("a group of any goes back to all of them", async () => {
    const { onDraft, user } = await setup({ draft: draft({ any: [cond("n1", "is", "x"), cond("a1", "=", "2")] }) });
    await openPanel(user);
    await user.selectOptions(screen.getByLabelText("Match"), "all");
    expect(onDraft).toHaveBeenCalledWith(draft({ all: [cond("n1", "is", "x"), cond("a1", "=", "2")] }));
  });

  test("a group is added at the top, and a group inside one holds conditions only", async () => {
    const { onDraft, user } = await setup({ draft: draft({ all: [{ any: [cond("n1", "is", "x")] }] }) });
    await openPanel(user);
    expect(screen.getByRole("group", { name: "Group of conditions" })).toBeInTheDocument();
    expect(screen.getAllByRole("button", { name: "Add a group" })).toHaveLength(1);
    await user.click(screen.getByRole("button", { name: "Remove this group" }));
    expect(onDraft).toHaveBeenCalledWith(draft({ all: [] }));
  });

  test("a top group is added with nothing in it", async () => {
    const { onDraft, user } = await setup();
    await openPanel(user);
    await user.click(screen.getByRole("button", { name: "Add a group" }));
    expect(onDraft).toHaveBeenCalledWith(draft({ all: [{ all: [] }] }));
  });

  test("a condition is added inside a nested group", async () => {
    const { onDraft, user } = await setup({ draft: draft({ all: [{ any: [] }] }) });
    await openPanel(user);
    const inner = screen.getByRole("group", { name: "Group of conditions" });
    await user.click(within(inner).getByRole("button", { name: "Add a condition" }));
    expect(onDraft).toHaveBeenCalledWith(draft({ all: [{ any: [cond("n1", "is", "")] }] }));
  });
});

describe("sorts", () => {
  test("a sort is added on a column that is not sorted yet", async () => {
    const { onDraft, user } = await setup();
    await openPanel(user);
    await user.click(screen.getByRole("button", { name: "Add a sort" }));
    expect(onDraft).toHaveBeenCalledWith(draft({ all: [] }, [{ column: "n1", dir: "asc" }]));
  });

  test("a sort changes its column and its direction, and is removed", async () => {
    const { onDraft, user } = await setup({ draft: draft({ all: [] }, [{ column: "n1", dir: "asc" }]) });
    await openPanel(user);
    await user.selectOptions(screen.getByLabelText("Direction"), "desc");
    expect(onDraft).toHaveBeenLastCalledWith(draft({ all: [] }, [{ column: "n1", dir: "desc" }]));
    await user.selectOptions(screen.getByLabelText("Sort by"), "a1");
    expect(onDraft).toHaveBeenLastCalledWith(draft({ all: [] }, [{ column: "a1", dir: "asc" }]));
    await user.click(screen.getByRole("button", { name: "Remove this sort" }));
    expect(onDraft).toHaveBeenLastCalledWith(draft({ all: [] }, []));
  });

  test("a choice list, a link and a file are not offered for a sort", async () => {
    const { user } = await setup({ draft: draft({ all: [] }, [{ column: "n1", dir: "asc" }]) });
    await openPanel(user);
    const offered = within(screen.getByLabelText("Sort by")).getAllByRole("option").map((option) => option.textContent);
    expect(offered).not.toContain("Tags");
    expect(offered).not.toContain("Projects");
    expect(offered).not.toContain("Files");
  });

  test("no more than three sorts are kept", async () => {
    const three: Sort[] = [
      { column: "n1", dir: "asc" },
      { column: "a1", dir: "asc" },
      { column: "d1", dir: "asc" },
    ];
    const { user } = await setup({ draft: draft({ all: [] }, three) });
    await openPanel(user);
    expect(screen.queryByRole("button", { name: "Add a sort" })).not.toBeInTheDocument();
  });
});
