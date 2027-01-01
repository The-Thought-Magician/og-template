import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, test, vi } from "vitest";
import { type GridProps, Grid } from "@/components/tables/grid";
import type { Book, BookTable, TableRow, TableView } from "@/lib/api";
import { contextOf } from "@/lib/tables";
import { config, json, open } from "./server";

const col = (id: string, title: string, kind: BookTable["columns"][number]["kind"], options: Record<string, unknown> = {}) => ({ id, title, kind, options });
const columns = [
  col("n1", "Name", "text"),
  col("a1", "Amount", "number", { decimals: 2, sign: "$" }),
  col("s1", "Status", "choice", { choices: [{ id: "x1", name: "Doing", colour: "blue" }, { id: "x2", name: "Done", colour: "green" }] }),
  col("tg", "Tags", "choices", { choices: [{ id: "x1", name: "Doing", colour: "blue" }, { id: "x2", name: "Done", colour: "green" }] }),
  col("ck", "Done?", "checkbox"),
  col("dt", "Due", "date"),
  col("p1", "Owner", "person"),
  col("r1", "Stars", "rating"),
  col("l1", "Projects", "link", { table: "t2" }),
  col("f1", "Files", "file"),
  col("fo", "Total", "formula", { formula: "1", result: "number" }),
];
const table: BookTable = { id: "t1", title: "Tasks", rows: 2, columns, views: [] };
const projects: BookTable = { id: "t2", title: "Projects", rows: 1, columns: [col("n2", "Title", "text")], views: [] };
const book: Book = {
  id: "b1",
  title: "Plan",
  colour: "blue",
  archived: false,
  team_id: "t",
  role: "member",
  people: [{ user_id: "u1", name: "Ada", email: "ada@example.com", role: "owner" }],
  tables: [table, projects],
};
const view: TableView = { id: "v1", title: "Grid", kind: "grid", options: {}, shared: null };
const ctx = contextOf(book, "UTC");
const row = (id: string, cells: Record<string, unknown>): TableRow => ({ id, cells });
const first = row("r1", { n1: "Ada", a1: "12.50", s1: "x1", tg: ["x1"], ck: true, dt: "2026-12-31", p1: "u1", r1: 3, l1: { rows: [], total: 0 }, f1: [], fo: "14" });
const second = row("r2", { n1: "Bob", a1: null, s1: null, tg: null, ck: null, dt: null, p1: null, r1: null, l1: null, f1: [{ id: "f8", name: "old.pdf" }], fo: "0" });
const many = (count: number) => Array.from({ length: count }, (_, index) => row(`x${index}`, { n1: `Row ${index}` }));

afterEach(() => {
  vi.restoreAllMocks();
});

async function setup(props: Partial<GridProps> = {}, options: { rows?: TableRow[]; files?: boolean; routes?: Record<string, () => Response> } = {}) {
  const rows = options.rows ?? [first, second];
  const spies = {
    act: vi.fn(async (change: () => Promise<unknown>) => {
      await change();
      return true;
    }),
    edit: vi.fn(async () => true),
    remove: vi.fn(async () => true),
    add: vi.fn(async () => true),
    move: vi.fn(async () => true),
    reload: vi.fn(),
    more: vi.fn(),
    open: vi.fn(),
  };
  const calls = open(
    <Grid book={book} table={table} view={view} ctx={ctx} rows={rows} total={rows.length} hasMore={false} {...spies} {...props} />,
    { "GET /api/config": () => json({ ...config, files: options.files ?? false }), ...options.routes },
  );
  // The session draws nothing until its settings load, so the grid is waited for.
  await screen.findByRole("grid");
  return { ...spies, calls, user: userEvent.setup() };
}

const cell = (name: string) => screen.getByRole("gridcell", { name });
// Two rows have an empty link; the first is the row the tests change.
const emptyLink = () => screen.getAllByRole("gridcell", { name: "Projects: Empty" })[0];

describe("drawing the grid", () => {
  test("shows each cell as text with its name, and an empty cell as empty", async () => {
    await setup();
    expect(cell("Name: Ada")).toBeInTheDocument();
    expect(cell("Amount: $12.50")).toBeInTheDocument();
    expect(cell("Status: Doing")).toBeInTheDocument();
    expect(cell("Tags: Doing")).toBeInTheDocument();
    expect(cell("Done?: Yes")).toBeInTheDocument();
    expect(cell("Owner: Ada")).toBeInTheDocument();
    expect(cell("Stars: 3")).toBeInTheDocument();
    expect(cell("Amount: Empty")).toBeInTheDocument();
    expect(screen.getByText(/^2 rows/)).toBeInTheDocument();
  });

  test("draws only the rows near the screen", async () => {
    await setup({}, { rows: many(100) });
    // The grid first draws its opening rows, then keeps only the rows near the screen once it has measured it.
    // A row is 36px, so the screen of 768px and the rows above and below it reach the 42nd row.
    await waitFor(() => expect(screen.queryByRole("checkbox", { name: "Select row 43" })).not.toBeInTheDocument());
    expect(screen.getByRole("checkbox", { name: "Select row 1" })).toBeInTheDocument();
    expect(screen.getByRole("checkbox", { name: "Select row 42" })).toBeInTheDocument();
  });

  test("offers more rows when the view has more", async () => {
    const { more, user } = await setup({ hasMore: true });
    expect(screen.getByText(/and more below/)).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Show more rows" }));
    expect(more).toHaveBeenCalled();
  });

  test("opens a row by its Open button, for a viewer too", async () => {
    const { open, user } = await setup({ book: { ...book, role: "viewer" } });
    expect(screen.queryByRole("checkbox", { name: "Select row 1" })).not.toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Open row 2" }));
    expect(open).toHaveBeenCalledWith("r2");
  });

  test("says a worked out value cannot be edited", async () => {
    const { user, edit } = await setup();
    await user.click(cell("Total: 14"));
    await user.keyboard("{Enter}");
    expect(screen.getByRole("status")).toHaveTextContent("This value is worked out and cannot be edited.");
    expect(edit).not.toHaveBeenCalled();
  });
});

describe("keys", () => {
  test("Enter edits a text cell, and the new text is saved", async () => {
    const { user, edit } = await setup();
    await user.click(cell("Name: Ada"));
    await user.keyboard("{Enter}");
    const input = screen.getByRole("textbox", { name: "Name" });
    expect(input).toHaveValue("Ada");
    await user.clear(input);
    await user.type(input, "Grace{Enter}");
    expect(edit).toHaveBeenCalledWith([{ id: "r1", cells: { n1: "Grace" } }], "", true);
  });

  test("typing a key starts the edit with that key", async () => {
    const { user } = await setup();
    await user.click(cell("Name: Ada"));
    await user.keyboard("Z");
    expect(screen.getByRole("textbox", { name: "Name" })).toBeInTheDocument();
  });

  test("Escape cancels the edit and saves nothing", async () => {
    const { user, edit } = await setup();
    await user.click(cell("Name: Ada"));
    await user.keyboard("{Enter}");
    await user.type(screen.getByRole("textbox", { name: "Name" }), "x{Escape}");
    expect(screen.queryByRole("textbox", { name: "Name" })).not.toBeInTheDocument();
    expect(edit).not.toHaveBeenCalled();
  });

  test("Tab saves and moves to the next cell", async () => {
    const { user, edit } = await setup();
    await user.click(cell("Name: Ada"));
    await user.keyboard("{Enter}");
    const input = screen.getByRole("textbox", { name: "Name" });
    await user.clear(input);
    await user.type(input, "Grace{Tab}");
    expect(edit).toHaveBeenCalledWith([{ id: "r1", cells: { n1: "Grace" } }], "", true);
    expect(cell("Amount: $12.50")).toHaveFocus();
  });

  test("arrow keys move from cell to cell", async () => {
    const { user } = await setup();
    await user.click(cell("Name: Ada"));
    await user.keyboard("{ArrowDown}");
    expect(cell("Name: Bob")).toHaveFocus();
    await user.keyboard("{ArrowRight}");
    expect(cell("Amount: Empty")).toHaveFocus();
    await user.keyboard("{ArrowUp}{ArrowLeft}");
    expect(cell("Name: Ada")).toHaveFocus();
  });

  test("Delete clears the cell", async () => {
    const { user, edit } = await setup();
    await user.click(cell("Name: Ada"));
    await user.keyboard("{Delete}");
    expect(edit).toHaveBeenCalledWith([{ id: "r1", cells: { n1: null } }], "Cleared 1 row.");
  });

  test("a value that is the same as before is not sent", async () => {
    const { user, edit } = await setup();
    await user.click(cell("Name: Ada"));
    await user.keyboard("{Enter}{Enter}");
    expect(edit).not.toHaveBeenCalled();
  });

  test("a double click starts the edit", async () => {
    const { user } = await setup();
    await user.dblClick(cell("Name: Ada"));
    expect(screen.getByRole("textbox", { name: "Name" })).toHaveValue("Ada");
  });

  test("an empty cell of a new row that is left empty is not sent", async () => {
    const { user, edit } = await setup({}, { rows: [first, row("r3", {})] });
    await user.click(cell("Name: Empty"));
    await user.keyboard("{Enter}{Enter}");
    expect(edit).not.toHaveBeenCalled();
  });

  test("a number that does not read says why and saves nothing", async () => {
    const { user, edit } = await setup();
    await user.click(cell("Amount: $12.50"));
    await user.keyboard("{Enter}");
    const input = screen.getByRole("textbox", { name: "Amount" });
    await user.clear(input);
    await user.type(input, "abc{Enter}");
    expect(screen.getByRole("alert")).toHaveTextContent("Use a number like 12.5.");
    expect(edit).not.toHaveBeenCalled();
  });

  test("Shift and an arrow select a block, which Delete clears", async () => {
    const { user, edit } = await setup();
    await user.click(cell("Name: Ada"));
    await user.keyboard("{Shift>}{ArrowDown}{/Shift}");
    await user.keyboard("{Delete}");
    expect(edit).toHaveBeenCalledWith(
      [
        { id: "r1", cells: { n1: null } },
        { id: "r2", cells: { n1: null } },
      ],
      "Cleared 2 rows.",
    );
  });

  test("a block with nothing to clear says so", async () => {
    const { user, edit } = await setup();
    await user.click(cell("Files: old.pdf"));
    await user.keyboard("{Delete}");
    expect(screen.getByRole("status")).toHaveTextContent("Nothing in this block can be cleared here.");
    expect(edit).not.toHaveBeenCalled();
  });

  test("F2 starts an edit, and Escape ends a block so that Delete clears only the active row", async () => {
    const { user, edit } = await setup();
    await user.click(cell("Name: Ada"));
    await user.keyboard("{F2}");
    expect(screen.getByRole("textbox", { name: "Name" })).toBeInTheDocument();
    await user.keyboard("{Escape}");
    await user.click(cell("Name: Ada"));
    await user.keyboard("{Shift>}{ArrowDown}{/Shift}{Escape}{Delete}");
    expect(edit).toHaveBeenCalledTimes(1);
    expect(edit).toHaveBeenCalledWith([{ id: "r2", cells: { n1: null } }], "Cleared 1 row.");
  });

  test("Backspace clears the cell, and Control with a letter does not start an edit", async () => {
    const { user, edit } = await setup();
    await user.click(cell("Name: Ada"));
    await user.keyboard("{Control>}z{/Control}");
    expect(screen.queryByRole("textbox", { name: "Name" })).not.toBeInTheDocument();
    await user.keyboard("{Backspace}");
    expect(edit).toHaveBeenCalledWith([{ id: "r1", cells: { n1: null } }], "Cleared 1 row.");
  });
});

describe("the editors", () => {
  test("a checkbox is ticked with a click", async () => {
    const { user, edit } = await setup();
    await user.click(cell("Done?: Yes"));
    await user.keyboard("{Enter}");
    await user.click(screen.getByRole("checkbox", { name: "Done?" }));
    expect(edit).toHaveBeenCalledWith([{ id: "r1", cells: { ck: null } }], "", true);
  });

  test("a choice is picked from its list", async () => {
    const { user, edit } = await setup();
    await user.click(cell("Status: Doing"));
    await user.keyboard("{Enter}");
    await user.selectOptions(screen.getByRole("combobox", { name: "Status" }), "Done");
    expect(edit).toHaveBeenCalledWith([{ id: "r1", cells: { s1: "x2" } }], "", true);
  });

  test("a new choice is made from the editor", async () => {
    const { user, act, calls } = await setup({}, { routes: { "POST /api/columns/s1": () => new Response(null, { status: 204 }) } });
    await user.click(cell("Status: Doing"));
    await user.keyboard("{Enter}");
    await user.type(screen.getByRole("textbox", { name: "New choice for Status" }), "Later");
    await user.click(screen.getByRole("button", { name: "Make the choice" }));
    expect(act).toHaveBeenCalled();
    const sent = calls.find((call) => call.route === "POST /api/columns/s1")!.body as { options: { choices: { name: string }[] } };
    expect(sent.options.choices.map((choice) => choice.name)).toEqual(["Doing", "Done", "Later"]);
  });

  test("choices are ticked and saved with Done", async () => {
    const { user, edit } = await setup();
    await user.click(cell("Tags: Doing"));
    await user.keyboard("{Enter}");
    await user.click(screen.getByRole("checkbox", { name: "Done" }));
    await user.click(screen.getByRole("button", { name: "Done" }));
    expect(edit).toHaveBeenCalledWith([{ id: "r1", cells: { tg: ["x1", "x2"] } }], "", true);
  });

  test("an editor of choices can be cancelled", async () => {
    const { user, edit } = await setup();
    await user.click(cell("Tags: Doing"));
    await user.keyboard("{Enter}");
    await user.click(screen.getByRole("button", { name: "Cancel" }));
    expect(edit).not.toHaveBeenCalled();
  });

  test("a person is picked, or nobody", async () => {
    const { user, edit } = await setup();
    await user.click(cell("Owner: Ada"));
    await user.keyboard("{Enter}");
    await user.selectOptions(screen.getByRole("combobox", { name: "Owner" }), "Nobody");
    expect(edit).toHaveBeenCalledWith([{ id: "r1", cells: { p1: null } }], "", true);
  });

  test("a rating is picked from 1 to 5", async () => {
    const { user, edit } = await setup();
    await user.click(cell("Stars: 3"));
    await user.keyboard("{Enter}");
    await user.selectOptions(screen.getByRole("combobox", { name: "Stars" }), "4 of 5");
    expect(edit).toHaveBeenCalledWith([{ id: "r1", cells: { r1: 4 } }], "", true);
  });

  test("a date is picked in its field", async () => {
    const { user, edit } = await setup();
    await user.click(cell("Due: Dec 31, 2026"));
    await user.keyboard("{Enter}");
    fireEvent.change(screen.getByLabelText("Due"), { target: { value: "2027-01-05" } });
    await user.keyboard("{Enter}");
    expect(edit).toHaveBeenCalledWith([{ id: "r1", cells: { dt: "2027-01-05" } }], "", true);
  });

  test("links are searched in the linked table and added", async () => {
    const { user, edit, calls } = await setup({}, { routes: { "POST /api/tables/t2/query": () => json({ rows: [row("p1", { n2: "Plan" })], total: 1, next: null }) } });
    await user.click(emptyLink());
    await user.keyboard("{Enter}");
    await user.type(screen.getByRole("searchbox", { name: "Search Projects" }), "Pl");
    await user.click(screen.getByRole("button", { name: "Search" }));
    await user.click(await screen.findByRole("checkbox", { name: "Plan" }));
    await user.click(screen.getByRole("button", { name: "Done" }));
    expect(edit).toHaveBeenCalledWith([{ id: "r1", cells: { l1: { add: ["p1"], remove: [] } } }], "", false);
    expect(calls.find((call) => call.route === "POST /api/tables/t2/query")?.body).toMatchObject({ search: "Pl", limit: 50 });
  });

  test("a link search that fails says so", async () => {
    const { user } = await setup({}, { routes: { "POST /api/tables/t2/query": () => json({ detail: "No." }, 500) } });
    await user.click(emptyLink());
    await user.keyboard("{Enter}");
    await user.click(screen.getByRole("button", { name: "Search" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Could not search the table. Try again.");
  });

  test("a link that is left unchanged is cancelled", async () => {
    const { user, edit } = await setup();
    await user.click(emptyLink());
    await user.keyboard("{Enter}");
    await user.click(screen.getByRole("button", { name: "Done" }));
    expect(edit).not.toHaveBeenCalled();
  });

  test("files say they are off when they are", async () => {
    const { user } = await setup({}, { files: false });
    await user.click(cell("Files: old.pdf"));
    await user.keyboard("{Enter}");
    expect(screen.getByRole("alert")).toHaveTextContent("Files are turned off.");
  });

  test("a file is attached from the person's files, downloaded and removed", async () => {
    const click = vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => undefined);
    const { user, reload, calls } = await setup(
      {},
      {
        files: true,
        routes: {
          "GET /api/files": () => json({ files: [{ id: "f9", name: "plan.pdf", size: 1, type: "application/pdf", created_at: "" }], used_bytes: 1, max_total_bytes: 9, max_file_bytes: 9 }),
          "POST /api/rows/r2/files/f1": () => new Response(null, { status: 204 }),
          "DELETE /api/rows/r2/files/f1/f8": () => new Response(null, { status: 204 }),
          "GET /api/rows/r2/files/f1/f8/download": () => json({ url: "https://files.example/old" }),
        },
      },
    );
    await user.click(cell("Files: old.pdf"));
    await user.keyboard("{Enter}");
    await user.click(screen.getByRole("button", { name: "Download old.pdf" }));
    expect(click).toHaveBeenCalled();
    await user.click(screen.getByRole("button", { name: "Remove old.pdf from this row" }));
    expect(calls.some((call) => call.route === "DELETE /api/rows/r2/files/f1/f8")).toBe(true);
    await user.selectOptions(await screen.findByRole("combobox", { name: "Choose a file to attach" }), "f9");
    await user.click(screen.getByRole("button", { name: "Attach the file" }));
    expect(calls.find((call) => call.route === "POST /api/rows/r2/files/f1")?.body).toEqual({ file_id: "f9" });
    expect(reload).toHaveBeenCalledTimes(2);
  });
});

describe("paste and copy", () => {
  test("a pasted block fills the rows from the active cell", async () => {
    const { user, edit } = await setup();
    await user.click(cell("Amount: $12.50"));
    fireEvent.paste(cell("Amount: $12.50"), { clipboardData: { getData: () => "5\n6" } });
    expect(edit).toHaveBeenCalledWith(
      [
        { id: "r1", cells: { a1: "5" } },
        { id: "r2", cells: { a1: "6" } },
      ],
      "Pasted 2 cells.",
    );
  });

  test("a pasted text that does not read changes nothing and says where", async () => {
    const { user, edit } = await setup();
    await user.click(cell("Amount: $12.50"));
    fireEvent.paste(cell("Amount: $12.50"), { clipboardData: { getData: () => "abc" } });
    expect(screen.getByRole("status")).toHaveTextContent("Row 1, Amount: Use a number like 12.5.");
    expect(edit).not.toHaveBeenCalled();
  });

  test("a paste into worked out cells says nothing could be pasted", async () => {
    const { user, edit } = await setup();
    await user.click(cell("Total: 14"));
    fireEvent.paste(cell("Total: 14"), { clipboardData: { getData: () => "3" } });
    expect(screen.getByRole("status")).toHaveTextContent("Nothing could be pasted here.");
    expect(edit).not.toHaveBeenCalled();
  });

  test("a paste that goes past the rows says what was left out", async () => {
    const { user, edit } = await setup({}, { rows: [first] });
    await user.click(cell("Amount: $12.50"));
    fireEvent.paste(cell("Amount: $12.50"), { clipboardData: { getData: () => "5\n6" } });
    expect(screen.getByRole("status")).toHaveTextContent("1 row did not fit and was left out.");
    expect(edit).toHaveBeenCalledWith([{ id: "r1", cells: { a1: "5" } }], "Pasted 1 cell.");
  });

  test("a paste that goes past the rows says how many rows were left out, in the plural", async () => {
    const { user, edit } = await setup({}, { rows: [first] });
    await user.click(cell("Amount: $12.50"));
    fireEvent.paste(cell("Amount: $12.50"), { clipboardData: { getData: () => "5\n6\n7" } });
    expect(screen.getByRole("status")).toHaveTextContent("2 rows did not fit and were left out.");
    expect(edit).toHaveBeenCalledWith([{ id: "r1", cells: { a1: "5" } }], "Pasted 1 cell.");
  });

  test("a paste into a file or a link cell says those cells were left out", async () => {
    const { user, edit } = await setup();
    await user.click(cell("Name: Ada"));
    fireEvent.paste(cell("Name: Ada"), { clipboardData: { getData: () => "Zed" + "\t".repeat(10) } });
    expect(screen.getByRole("status")).toHaveTextContent("3 cells cannot take a paste and were left out.");
    expect(edit).toHaveBeenCalledTimes(1);
    expect((edit.mock.calls[0] as unknown[])[0]).toEqual([{ id: "r1", cells: expect.objectContaining({ n1: "Zed", a1: null, r1: null }) }]);
  });

  test("one cell that cannot take a paste is left out, in the singular", async () => {
    const { user, edit } = await setup();
    await user.click(cell("Stars: 3"));
    fireEvent.paste(cell("Stars: 3"), { clipboardData: { getData: () => "4\tProject" } });
    expect(screen.getByRole("status")).toHaveTextContent("1 cell cannot take a paste and was left out.");
    expect(edit).toHaveBeenCalledWith([{ id: "r1", cells: { r1: 4 } }], "Pasted 1 cell.");
  });

  test("copy puts the cell, or the block, on the clipboard as text", async () => {
    const { user } = await setup();
    const setData = vi.fn();
    await user.click(cell("Name: Ada"));
    fireEvent.copy(cell("Name: Ada"), { clipboardData: { setData } });
    expect(setData).toHaveBeenCalledWith("text/plain", "Ada");
    await user.keyboard("{Shift>}{ArrowDown}{/Shift}");
    fireEvent.copy(screen.getByRole("gridcell", { name: "Name: Bob" }), { clipboardData: { setData } });
    expect(setData).toHaveBeenLastCalledWith("text/plain", "Ada\nBob");
  });

  test("copy from a header control is left alone", async () => {
    await setup();
    const setData = vi.fn();
    fireEvent.copy(screen.getByRole("button", { name: "Name" }), { clipboardData: { setData } });
    expect(setData).not.toHaveBeenCalled();
  });

  test("a paste into a header control is left alone", async () => {
    const { edit } = await setup();
    fireEvent.paste(screen.getByRole("button", { name: "Name" }), { clipboardData: { getData: () => "x" } });
    expect(edit).not.toHaveBeenCalled();
  });

  test("a paste wider than the columns keeps only the columns there are", async () => {
    const { user, edit } = await setup();
    await user.click(cell("Stars: 3"));
    fireEvent.paste(cell("Stars: 3"), { clipboardData: { getData: () => "5\t1\t2\t3\t4\t5" } });
    expect(screen.getByRole("status")).toHaveTextContent("3 cells cannot take a paste and were left out.");
    expect(edit).toHaveBeenCalledWith([{ id: "r1", cells: { r1: 5 } }], "Pasted 1 cell.");
  });

  test("a paste holds at most 500 rows, and says the rest did not fit", async () => {
    const { user, edit } = await setup({}, { rows: many(600) });
    await user.click(cell("Name: Row 0"));
    fireEvent.paste(cell("Name: Row 0"), { clipboardData: { getData: () => Array.from({ length: 501 }, () => "A").join("\n") } });
    expect(screen.getByRole("status")).toHaveTextContent("1 row did not fit and was left out.");
    expect(edit).toHaveBeenCalledTimes(1);
    expect((edit.mock.calls[0] as unknown[])[0]).toHaveLength(500);
    expect((edit.mock.calls[0] as unknown[])[1]).toBe("Pasted 500 cells.");
  });
});

describe("a viewer", () => {
  const viewer = { ...book, role: "viewer" as const };

  test("reads the cells and changes nothing", async () => {
    const { user, edit, add, remove, move } = await setup({ book: viewer });
    expect(cell("Name: Ada")).toBeInTheDocument();
    expect(screen.queryByRole("checkbox", { name: "Select row 1" })).not.toBeInTheDocument();
    expect(screen.queryByRole("combobox", { name: "Move row 1" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Add a row" })).not.toBeInTheDocument();
    expect(screen.queryByRole("separator", { name: "Width of Name" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Name" })).not.toBeInTheDocument();
    await user.click(cell("Name: Ada"));
    await user.keyboard("{Enter}Z{Delete}");
    fireEvent.paste(cell("Name: Ada"), { clipboardData: { getData: () => "x" } });
    expect(screen.queryByRole("textbox", { name: "Name" })).not.toBeInTheDocument();
    expect(edit).not.toHaveBeenCalled();
    expect(add).not.toHaveBeenCalled();
    expect(remove).not.toHaveBeenCalled();
    expect(move).not.toHaveBeenCalled();
  });

  test("can still copy a block", async () => {
    const { user } = await setup({ book: viewer });
    const setData = vi.fn();
    await user.click(cell("Name: Ada"));
    fireEvent.copy(cell("Name: Ada"), { clipboardData: { setData } });
    expect(setData).toHaveBeenCalledWith("text/plain", "Ada");
  });
});

describe("rows", () => {
  test("rows are selected and removed after asking", async () => {
    const { user, remove } = await setup();
    await user.click(screen.getByRole("checkbox", { name: "Select row 1" }));
    await user.click(screen.getByRole("button", { name: "Remove 1 selected row" }));
    await user.click(screen.getByRole("button", { name: "Remove the rows" }));
    expect(remove).toHaveBeenCalledWith(["r1"], "Removed 1 row.");
    await waitFor(() => expect(screen.queryByRole("button", { name: "Remove 1 selected row" })).not.toBeInTheDocument());
  });

  test("the removal button is shown only when a row is ticked", async () => {
    const { user } = await setup();
    expect(screen.queryByRole("button", { name: "Remove 0 selected rows" })).not.toBeInTheDocument();
    await user.click(screen.getByRole("checkbox", { name: "Select row 1" }));
    expect(screen.getByRole("button", { name: "Remove 1 selected row" })).toBeEnabled();
  });

  test("a sample row says so on the same line as its tick, Move and Open", async () => {
    await setup({}, { rows: [{ ...row("s1", { n1: "Ada" }), sample: true }] });
    expect(screen.getByText("Sample").parentElement).toHaveClass("whitespace-nowrap");
    expect(screen.getByRole("checkbox", { name: "Select row 1" }).closest("span.whitespace-nowrap")).toBe(screen.getByText("Sample").parentElement);
  });

  test("a row is laid out with its tick, Move and Open on one line, and a thin line under it", async () => {
    await setup();
    // The grid scrolls in its own frame, both ways, so its head stays in view.
    expect(screen.getByRole("grid").parentElement).toHaveClass("relative", "overflow-auto");
    const open = screen.getByRole("button", { name: "Open row 1" });
    const line = open.parentElement!;
    expect(line).toHaveClass("flex", "items-center", "whitespace-nowrap");
    expect(line).toContainElement(screen.getByRole("checkbox", { name: "Select row 1" }));
    expect(line).toContainElement(screen.getByRole("combobox", { name: "Move row 1" }));
    expect(open).not.toHaveClass("mt-1");
    expect(open.closest("tr")).toHaveClass("border-t", "border-border");
  });

  test("a row is added", async () => {
    const { user, add } = await setup();
    await user.click(screen.getByRole("button", { name: "Add a row" }));
    expect(add).toHaveBeenCalledWith(1);
  });

  test("a row moves to the top, up, down or to the bottom from its menu", async () => {
    const { user, move } = await setup();
    await user.selectOptions(screen.getByRole("combobox", { name: "Move row 2" }), "top");
    expect(move).toHaveBeenLastCalledWith("r2", "r1");
    await user.selectOptions(screen.getByRole("combobox", { name: "Move row 1" }), "bottom");
    expect(move).toHaveBeenLastCalledWith("r1", null);
  });

  test("the row above the last moves down to the bottom", async () => {
    const { user, move } = await setup({}, { rows: many(3) });
    await user.selectOptions(screen.getByRole("combobox", { name: "Move row 2" }), "down");
    expect(move).toHaveBeenLastCalledWith("x1", null);
  });

  test("a row is unselected by its checkbox again", async () => {
    const { user } = await setup();
    await user.click(screen.getByRole("checkbox", { name: "Select row 1" }));
    expect(screen.getByRole("button", { name: "Remove 1 selected row" })).toBeEnabled();
    await user.click(screen.getByRole("checkbox", { name: "Select row 1" }));
    expect(screen.queryByRole("button", { name: "Remove 0 selected rows" })).not.toBeInTheDocument();
  });

  test("a removal the server refuses keeps the rows selected", async () => {
    const { user } = await setup({ remove: vi.fn(async () => false) });
    await user.click(screen.getByRole("checkbox", { name: "Select row 1" }));
    await user.click(screen.getByRole("button", { name: "Remove 1 selected row" }));
    await user.click(screen.getByRole("button", { name: "Remove the rows" }));
    await waitFor(() => expect(screen.getByRole("checkbox", { name: "Select row 1" })).toBeChecked());
    expect(screen.getByRole("button", { name: "Remove 1 selected row" })).toBeEnabled();
  });

  test("a row moves down past the next one", async () => {
    const { user, move } = await setup({}, { rows: many(3) });
    await user.selectOptions(screen.getByRole("combobox", { name: "Move row 1" }), "down");
    expect(move).toHaveBeenLastCalledWith("x0", "x2");
    await user.selectOptions(screen.getByRole("combobox", { name: "Move row 2" }), "up");
    expect(move).toHaveBeenLastCalledWith("x1", "x0");
  });
});

describe("column widths", () => {
  test("a width is set with the arrow keys and saved in the view", async () => {
    const { user, calls } = await setup({}, { routes: { "POST /api/views/v1": () => new Response(null, { status: 204 }) } });
    const separator = screen.getByRole("separator", { name: "Width of Name" });
    separator.focus();
    await user.keyboard("{ArrowRight}");
    expect(calls.find((call) => call.route === "POST /api/views/v1")?.body).toEqual({ options: { widths: { n1: 190 } } });
  });

  test("a width is kept within its limits", async () => {
    const { user, calls } = await setup({ view: { ...view, options: { widths: { n1: 60 } } } }, { routes: { "POST /api/views/v1": () => new Response(null, { status: 204 }) } });
    screen.getByRole("separator", { name: "Width of Name" }).focus();
    await user.keyboard("{ArrowLeft}");
    expect(calls.find((call) => call.route === "POST /api/views/v1")?.body).toEqual({ options: { widths: { n1: 60 } } });
  });

  test("a width is dragged with the pointer and saved when the pointer is let go", async () => {
    const { calls } = await setup({}, { routes: { "POST /api/views/v1": () => new Response(null, { status: 204 }) } });
    const separator = screen.getByRole("separator", { name: "Width of Name" });
    const capture = vi.fn();
    separator.setPointerCapture = capture;
    fireEvent.keyDown(separator, { key: "Home" });
    fireEvent.pointerMove(separator, { clientX: 500 });
    fireEvent.pointerUp(separator);
    expect(calls.some((call) => call.route === "POST /api/views/v1")).toBe(false);
    const before = Number(separator.getAttribute("aria-valuenow"));
    fireEvent.pointerDown(separator, { clientX: 100, pointerId: 1 });
    expect(capture).toHaveBeenCalledWith(1);
    fireEvent.pointerMove(separator, { clientX: 130 });
    expect(separator).toHaveAttribute("aria-valuenow", String(before + 30));
    fireEvent.pointerUp(separator);
    await waitFor(() => expect(calls.find((call) => call.route === "POST /api/views/v1")?.body).toEqual({ options: { widths: { n1: before + 30 } } }));
  });

  test("a header menu opens with its options", async () => {
    const { user } = await setup();
    await user.click(within(screen.getByRole("columnheader", { name: /Amount/ })).getByRole("button", { name: "Amount" }));
    expect(screen.getByRole("group", { name: "Options for Amount" })).toBeInTheDocument();
  });

  test("a sorted column says its order to a screen reader, and an unsorted one says nothing", async () => {
    await setup({ view: { ...view, options: { sort: [{ column: "n1", dir: "desc" }, { column: "a1", dir: "asc" }] } } });
    expect(screen.getByRole("columnheader", { name: /Name/ })).toHaveAttribute("aria-sort", "descending");
    expect(screen.getByRole("columnheader", { name: /Amount/ })).toHaveAttribute("aria-sort", "ascending");
    expect(screen.getByRole("columnheader", { name: /Status/ })).not.toHaveAttribute("aria-sort");
  });

  test("a scroll draws the rows near the screen again", async () => {
    await setup({}, { rows: many(100) });
    fireEvent.scroll(window);
    expect(screen.getByRole("checkbox", { name: "Select row 1" })).toBeInTheDocument();
  });
});

describe("a grid shown where each row has its own page", () => {
  test("each row links to its record, named by its row number", async () => {
    await setup({ record: (id) => `/records/${id}` });
    expect(screen.getByRole("link", { name: "Record of row 1" })).toHaveAttribute("href", "/records/r1");
    expect(screen.getByRole("link", { name: "Record of row 2" })).toHaveAttribute("href", "/records/r2");
  });
});
