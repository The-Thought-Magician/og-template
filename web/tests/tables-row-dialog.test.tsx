import { cleanup, fireEvent, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, test, vi } from "vitest";
import { RowDialog, type RowDialogProps } from "@/components/tables/row-dialog";
import type { Book, BookTable, Role, TableColumn } from "@/lib/api";
import { contextOf } from "@/lib/tables";
import { config, json, open } from "./server";

type Answer = () => Response | Promise<Response>;

/** An answer that comes later, when the test says so. */
function later(): { answer: Answer; send: (reply: Response) => void } {
  let send!: (reply: Response) => void;
  const reply = new Promise<Response>((resolve) => {
    send = resolve;
  });
  return { answer: () => reply, send };
}

const col = (id: string, title: string, kind: TableColumn["kind"], options: Record<string, unknown> = {}): TableColumn => ({ id, title, kind, options });
const columns = [
  col("n1", "Name", "text"),
  col("a1", "Amount", "number", { decimals: 2 }),
  col("s1", "Status", "choice", { choices: [{ id: "x1", name: "Doing", colour: "blue" }, { id: "x2", name: "Done", colour: "green" }] }),
  col("w1", "Total", "formula", { formula: "1", result: "number" }),
  col("l1", "Projects", "link", { table: "t2" }),
  col("f1", "Files", "file"),
];
const table: BookTable = { id: "t1", title: "Tasks", rows: 2, columns, views: [] };
const projects: BookTable = { id: "t2", title: "Projects", rows: 1, columns: [col("n2", "Title", "text")], views: [] };
const book = (role: Role = "member"): Book => ({
  id: "b1",
  title: "Plan",
  colour: "blue",
  archived: false,
  team_id: "t",
  role,
  people: [
    { user_id: "u1", name: "Ada", email: "ada@example.com", role: "owner" },
    { user_id: "u2", name: null, email: "bob@example.com", role: "member" },
  ],
  tables: [table, projects],
});
const ctx = contextOf(book(), "UTC");
const row = { id: "r1", cells: { n1: "Ada task", a1: "12.5", s1: "x1", w1: "13", l1: { rows: [], total: 0 }, f1: [] }, comments: 2 };
const comments = [
  { id: "c1", user_id: "u1", name: "Ada", text: "First", created_at: "2026-01-01T10:00:00Z" },
  { id: "c2", user_id: "u2", name: null, text: "Second", created_at: "2026-01-02T10:00:00Z" },
];
const history = [
  {
    id: "h1",
    who: "Ada",
    at: "2026-01-03T10:00:00Z",
    cells: [
      { column_id: "a1", title: "Amount", kind: "number", old: "10", new: "12.5" },
      { column_id: "s1", title: "Status", kind: "choice", old: null, new: "x2" },
      { column_id: "l1", title: "Projects", kind: "link", old: { names: [], count: 0 }, new: { names: ["Launch", "Plan"], count: 3 } },
    ],
  },
];

afterEach(() => {
  vi.restoreAllMocks();
});

function setup(options: { role?: Role; ids?: string[]; rowId?: string; files?: boolean; routes?: Record<string, Answer | Answer[]> } = {}) {
  const spies = {
    act: vi.fn(async (change: () => Promise<unknown>) => {
      try {
        await change();
        return true;
      } catch {
        return false;
      }
    }),
    onRow: vi.fn(),
  };
  const current = book(options.role ?? "member");
  const props: RowDialogProps = {
    book: current,
    table,
    ctx,
    rowId: options.rowId ?? "r1",
    ids: options.ids ?? ["r1", "r2"],
    version: 0,
    ...spies,
  };
  const calls = open(<RowDialog {...props} />, {
    "GET /api/config": () => json({ ...config, files: options.files ?? false }),
    "GET /api/rows/r1": () => json(row),
    "GET /api/rows/r1/comments": () => json(comments),
    "GET /api/rows/r1/history": () => json(history),
    ...options.routes,
  });
  return { ...spies, calls, user: userEvent.setup() };
}

const cell = (name: string) => screen.findByText(name);

describe("the cells of the row", () => {
  test("shows the row by its name, each cell with its value, and an empty one as empty", async () => {
    setup();
    expect(await screen.findByRole("heading", { name: "Ada task" })).toBeInTheDocument();
    expect(await cell("12.50")).toBeInTheDocument();
    expect(screen.getByText("Doing")).toBeInTheDocument();
    expect(screen.getAllByText("Empty")).toHaveLength(2);
  });

  test("a worked out value says it cannot be changed, and has no change button", async () => {
    const { user } = setup();
    await screen.findByRole("heading", { name: "Ada task" });
    expect(screen.getByText("This value is worked out and cannot be changed.")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Change Total" })).not.toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Change Amount" }));
    expect(screen.getByLabelText("Amount")).toBeInTheDocument();
  });

  test("a viewer reads the cells and the comments, and changes nothing", async () => {
    setup({ role: "viewer" });
    await screen.findByRole("heading", { name: "Ada task" });
    expect(screen.queryByRole("button", { name: "Change Amount" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Edit the comment by Ada" })).not.toBeInTheDocument();
    expect(screen.queryByRole("textbox", { name: "Write a comment" })).not.toBeInTheDocument();
    expect(screen.getByText("First")).toBeInTheDocument();
  });

  test("a linked row is picked in the panel and the change is saved", async () => {
    const { user, calls } = setup({
      routes: {
        "POST /api/tables/t2/query": () => json({ rows: [{ id: "p1", cells: { n2: "Launch" } }], total: 1, next: null }),
        "POST /api/tables/t1/rows/change": () => json([row]),
      },
    });
    await screen.findByRole("heading", { name: "Ada task" });
    await user.click(screen.getByRole("button", { name: "Change Projects" }));
    await user.click(screen.getByRole("button", { name: "Search" }));
    await user.click(await screen.findByRole("checkbox", { name: "Launch" }));
    await user.click(screen.getByRole("button", { name: "Done" }));
    expect(calls.find((call) => call.route === "POST /api/tables/t1/rows/change")!.body).toEqual({ rows: [{ id: "r1", cells: { l1: { add: ["p1"], remove: [] } } }] });
  });

  test("a value is changed in its editor and saved when it is ended", async () => {
    const { user, act, calls } = setup({
      routes: { "POST /api/tables/t1/rows/change": () => json([row]) },
    });
    await screen.findByRole("heading", { name: "Ada task" });
    await user.click(screen.getByRole("button", { name: "Change Amount" }));
    const input = screen.getByLabelText("Amount");
    fireEvent.change(input, { target: { value: "13" } });
    await user.keyboard("{Enter}");
    expect(calls.find((call) => call.route === "POST /api/tables/t1/rows/change")!.body).toEqual({ rows: [{ id: "r1", cells: { a1: "13" } }] });
    expect(act).toHaveBeenCalled();
    expect(await screen.findByText("Saved Amount.")).toBeInTheDocument();
  });

  test("a value that is the same as before is not sent", async () => {
    const { user, calls } = setup();
    await screen.findByRole("heading", { name: "Ada task" });
    await user.click(screen.getByRole("button", { name: "Change Amount" }));
    await user.keyboard("{Enter}");
    expect(calls.some((call) => call.route === "POST /api/tables/t1/rows/change")).toBe(false);
  });

  test("a cleared value is saved as empty", async () => {
    const { user, calls } = setup({
      routes: { "POST /api/tables/t1/rows/change": () => json([row]) },
    });
    await screen.findByRole("heading", { name: "Ada task" });
    await user.click(screen.getByRole("button", { name: "Change Amount" }));
    fireEvent.change(screen.getByLabelText("Amount"), { target: { value: "" } });
    await user.keyboard("{Enter}");
    expect(calls.find((call) => call.route === "POST /api/tables/t1/rows/change")!.body).toEqual({ rows: [{ id: "r1", cells: { a1: null } }] });
  });

  test("an empty value that stays empty is not sent", async () => {
    const empty = { ...row, cells: { ...row.cells, a1: null } };
    const { user, calls } = setup({ routes: { "GET /api/rows/r1": () => json(empty) } });
    await screen.findByRole("heading", { name: "Ada task" });
    await user.click(screen.getByRole("button", { name: "Change Amount" }));
    await user.keyboard("{Enter}");
    expect(calls.some((call) => call.route === "POST /api/tables/t1/rows/change")).toBe(false);
  });

  test("a linked row shows the names of the rows it links to, each a link", async () => {
    const linked = { ...row, cells: { ...row.cells, l1: { rows: [{ id: "p1", name: "Launch" }], total: 1 } } };
    setup({ routes: { "GET /api/rows/r1": () => json(linked) } });
    await screen.findByRole("heading", { name: "Ada task" });
    expect(await screen.findByRole("link", { name: "Launch" })).toHaveAttribute("href", "/tables/b1?table=t2&row=p1");
  });

  test("a change the server refuses says why, and the value stays as it was", async () => {
    const { user } = setup({
      routes: { "POST /api/tables/t1/rows/change": () => json({ detail: "Row 1, Amount: No." }, 422) },
    });
    await screen.findByRole("heading", { name: "Ada task" });
    await user.click(screen.getByRole("button", { name: "Change Amount" }));
    fireEvent.change(screen.getByLabelText("Amount"), { target: { value: "13" } });
    await user.keyboard("{Enter}");
    expect(await screen.findByRole("alert")).toHaveTextContent("Row 1, Amount: No.");
    expect(screen.getByText("12.50")).toBeInTheDocument();
  });

  test("a file cell is changed in its own editor, and the row is read again after a file is attached", async () => {
    const { user, calls } = setup({
      files: true,
      routes: {
        "GET /api/files": () => json({ files: [{ id: "f9", name: "plan.pdf", size: 1, type: "application/pdf", created_at: "2026-01-01T00:00:00Z" }], used_bytes: 0, max_total_bytes: 1, max_file_bytes: 1 }),
        "POST /api/rows/r1/files/f1": () => new Response(null, { status: 204 }),
      },
    });
    await screen.findByRole("heading", { name: "Ada task" });
    await user.click(screen.getByRole("button", { name: "Change Files" }));
    await user.selectOptions(await screen.findByLabelText("Choose a file to attach"), "f9");
    await user.click(screen.getByRole("button", { name: "Attach the file" }));
    await waitFor(() => expect(calls.filter((call) => call.route === "GET /api/rows/r1")).toHaveLength(2));
    expect(calls.some((call) => call.route === "POST /api/rows/r1/files/f1")).toBe(true);
  });

  test("an editor with a value that does not read keeps its text, and closing then asks", async () => {
    const { user, onRow } = setup();
    await screen.findByRole("heading", { name: "Ada task" });
    await user.click(screen.getByRole("button", { name: "Change Amount" }));
    fireEvent.change(screen.getByLabelText("Amount"), { target: { value: "abc" } });
    await user.keyboard("{Enter}");
    expect(await screen.findByText("Use a number like 12.5.")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Close" }));
    expect(await screen.findByText("Leave without saving what you have typed?")).toBeInTheDocument();
    expect(onRow).not.toHaveBeenCalled();
    await user.click(screen.getByRole("button", { name: "Keep editing" }));
    expect(screen.queryByText("Leave without saving what you have typed?")).not.toBeInTheDocument();
  });

  test("Escape in an editor only cancels the edit", async () => {
    const { user, onRow } = setup();
    await screen.findByRole("heading", { name: "Ada task" });
    await user.click(screen.getByRole("button", { name: "Change Amount" }));
    await user.keyboard("{Escape}");
    expect(screen.queryByLabelText("Amount")).not.toBeInTheDocument();
    expect(onRow).not.toHaveBeenCalled();
  });
});

describe("comments", () => {
  test("a comment is added by a member, and the text is kept when it fails", async () => {
    const { user, calls } = setup({
      routes: { "POST /api/rows/r1/comments": () => json({ id: "c9", user_id: "u1", name: "Ada", text: "New", created_at: "2026-01-04T10:00:00Z" }, 201) },
    });
    const box = await screen.findByRole("textbox", { name: "Write a comment" });
    expect(screen.getByRole("button", { name: "Add the comment" })).toBeDisabled();
    await user.type(box, "New");
    await user.click(screen.getByRole("button", { name: "Add the comment" }));
    expect(await screen.findByText("Added the comment.")).toBeInTheDocument();
    expect(calls.find((call) => call.route === "POST /api/rows/r1/comments")!.body).toEqual({ text: "New" });
    expect(screen.getByRole("textbox", { name: "Write a comment" })).toHaveValue("");
  });

  test("a comment that fails to be added stays in the box", async () => {
    const { user } = setup({
      routes: { "POST /api/rows/r1/comments": () => json({ detail: "Too long." }, 422) },
    });
    await user.type(await screen.findByRole("textbox", { name: "Write a comment" }), "Long");
    await user.click(screen.getByRole("button", { name: "Add the comment" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Too long.");
    expect(screen.getByRole("textbox", { name: "Write a comment" })).toHaveValue("Long");
  });

  test("a writer edits their own comment, and the new text is saved", async () => {
    const { user, calls } = setup({ routes: { "POST /api/row-comments/c1": () => new Response(null, { status: 204 }) } });
    await user.click(await screen.findByRole("button", { name: "Edit the comment by Ada" }));
    const edit = screen.getByRole("textbox", { name: "Edit the comment" });
    await user.clear(edit);
    await user.type(edit, "Changed");
    await user.click(screen.getByRole("button", { name: "Save the comment" }));
    await screen.findByText("Saved the comment.");
    expect(calls.find((call) => call.route === "POST /api/row-comments/c1")!.body).toEqual({ text: "Changed" });
  });

  test("an edit can be cancelled", async () => {
    const { user } = setup();
    await user.click(await screen.findByRole("button", { name: "Edit the comment by Ada" }));
    await user.click(screen.getByRole("button", { name: "Cancel" }));
    expect(screen.queryByRole("textbox", { name: "Edit the comment" })).not.toBeInTheDocument();
  });

  test("a writer deletes their own comment after a question, and a member does not delete another's", async () => {
    const { user, calls } = setup({ routes: { "DELETE /api/row-comments/c1": () => new Response(null, { status: 204 }) } });
    await user.click(await screen.findByRole("button", { name: "Delete the comment by Ada" }));
    await user.click(screen.getByRole("button", { name: "Delete the comment" }));
    await screen.findByText("Deleted the comment.");
    expect(calls.some((call) => call.route === "DELETE /api/row-comments/c1")).toBe(true);
    expect(screen.queryByRole("button", { name: "Delete the comment by bob@example.com" })).not.toBeInTheDocument();
  });

  test("an owner deletes any comment", async () => {
    setup({ role: "owner" });
    expect(await screen.findByRole("button", { name: "Delete the comment by bob@example.com" })).toBeInTheDocument();
  });

  test("a comment written by someone without a name shows their email", async () => {
    setup();
    expect(await screen.findByText("bob@example.com")).toBeInTheDocument();
  });

  test("a comment being typed asks before the panel closes", async () => {
    const { user, onRow } = setup();
    await user.type(await screen.findByRole("textbox", { name: "Write a comment" }), "Half");
    await user.click(screen.getByRole("button", { name: "Close" }));
    expect(await screen.findByText("Leave without saving what you have typed?")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Leave without saving" }));
    expect(onRow).toHaveBeenCalledWith(null);
  });
});

describe("history", () => {
  test("each change is a plain sentence, and a link shows its names and how many more", async () => {
    setup();
    expect(await screen.findByText("Ada changed Amount from 10.00 to 12.50.")).toBeInTheDocument();
    expect(screen.getByText("Ada changed Status from empty to Done.")).toBeInTheDocument();
    expect(screen.getByText("Ada changed Projects from empty to Launch, Plan and 1 more.")).toBeInTheDocument();
  });

  test("a change with no history says so", async () => {
    setup({ routes: { "GET /api/rows/r1/history": () => json([]) } });
    expect(await screen.findByText("No changes yet.")).toBeInTheDocument();
  });

  test("a link that held no names reads as empty, and a value with no column reads without its options", async () => {
    setup({
      routes: {
        "GET /api/rows/r1/history": () =>
          json([
            {
              id: "h2",
              who: "Bob",
              at: "2026-01-05T10:00:00Z",
              cells: [
                { column_id: "l1", title: "Projects", kind: "link", old: { names: ["Gone"], count: 1 }, new: { names: [], count: 0 } },
                { column_id: "zz", title: "Old", kind: "choice", old: "x9", new: "x1" },
              ],
            },
          ]),
      },
    });
    expect(await screen.findByText("Bob changed Projects from Gone to empty.")).toBeInTheDocument();
    expect(screen.getByText("Bob changed Old from Removed choice to Removed choice.")).toBeInTheDocument();
  });
});

describe("moving between rows and closing", () => {
  test("the next row opens when nothing is typed, and the previous one is off at the first row", async () => {
    const { user, onRow } = setup();
    await screen.findByRole("heading", { name: "Ada task" });
    expect(screen.getByRole("button", { name: "Previous row" })).toBeDisabled();
    await user.click(screen.getByRole("button", { name: "Next row" }));
    expect(onRow).toHaveBeenCalledWith("r2");
  });

  test("the next row is off at the last row, and the previous one opens", async () => {
    const { user, onRow } = setup({ rowId: "r2", ids: ["r1", "r2"], routes: { "GET /api/rows/r2": () => json({ ...row, id: "r2" }), "GET /api/rows/r2/comments": () => json([]), "GET /api/rows/r2/history": () => json([]) } });
    await screen.findByRole("heading", { name: "Ada task" });
    expect(screen.getByRole("button", { name: "Next row" })).toBeDisabled();
    await user.click(screen.getByRole("button", { name: "Previous row" }));
    expect(onRow).toHaveBeenCalledWith("r1");
  });

  test("a row that is not among the loaded rows has no neighbours", async () => {
    setup({ ids: ["r7"] });
    await screen.findByRole("heading", { name: "Ada task" });
    expect(screen.getByRole("button", { name: "Previous row" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "Next row" })).toBeDisabled();
  });

  test("Close and Escape close the panel", async () => {
    const { user, onRow } = setup();
    await screen.findByRole("heading", { name: "Ada task" });
    await user.click(screen.getByRole("button", { name: "Close" }));
    expect(onRow).toHaveBeenLastCalledWith(null);
    fireEvent.keyDown(document, { key: "Escape" });
    expect(onRow).toHaveBeenCalledTimes(2);
  });

  test("a click on the backdrop closes the panel, and a click inside it does not", async () => {
    const { user, onRow } = setup();
    await screen.findByRole("heading", { name: "Ada task" });
    await user.click(screen.getByRole("heading", { name: "Ada task" }));
    expect(onRow).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("dialog"));
    expect(onRow).toHaveBeenCalledWith(null);
  });

  test("the browser's cancel asks the same way", async () => {
    const { onRow } = setup();
    await screen.findByRole("heading", { name: "Ada task" });
    fireEvent(screen.getByRole("dialog"), new Event("cancel", { cancelable: true }));
    expect(onRow).toHaveBeenCalledWith(null);
  });

  test("a row that cannot be read says so", async () => {
    setup({ routes: { "GET /api/rows/r1": () => json({ detail: "Nope." }, 404) } });
    expect(await screen.findByText("This row is no longer here.")).toBeInTheDocument();
  });

  test("a failed reading says why", async () => {
    setup({ routes: { "GET /api/rows/r1/comments": () => json({ detail: "Down." }, 500) } });
    expect(await screen.findByRole("alert")).toHaveTextContent("Down.");
  });
});

describe("answers that come late, and rows with no name", () => {
  test("a reading that comes after the panel has gone is not shown", async () => {
    const late = later();
    setup({ routes: { "GET /api/rows/r1": late.answer } });
    await screen.findByText("Loading");
    cleanup();
    late.send(json(row));
    await new Promise((done) => setTimeout(done, 0));
    expect(screen.queryByRole("heading", { name: "Ada task" })).not.toBeInTheDocument();
  });

  test("a failed reading that comes after the panel has gone is not shown", async () => {
    const late = later();
    setup({ routes: { "GET /api/rows/r1": late.answer } });
    await screen.findByText("Loading");
    cleanup();
    late.send(json({ detail: "Down." }, 500));
    await new Promise((done) => setTimeout(done, 0));
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  });

  test("a row with no name is titled Untitled row", async () => {
    setup({ routes: { "GET /api/rows/r1": () => json({ id: "r1", cells: { n1: null, a1: null, s1: null, w1: null, l1: { rows: [], total: 0 }, f1: [] }, comments: 0 }) } });
    expect(await screen.findByRole("heading", { name: "Untitled row" })).toBeInTheDocument();
  });

  test("an edited comment that fails to save stays open with its text", async () => {
    const { user } = setup({ routes: { "POST /api/row-comments/c1": () => json({ detail: "Too long." }, 422) } });
    await user.click(await screen.findByRole("button", { name: "Edit the comment by Ada" }));
    await user.type(screen.getByRole("textbox", { name: "Edit the comment" }), "!");
    await user.click(screen.getByRole("button", { name: "Save the comment" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Too long.");
    expect(screen.getByRole("textbox", { name: "Edit the comment" })).toHaveValue("First!");
  });
});

describe("what is typed", () => {
  test("a comment typed while the row is read again is kept", async () => {
    const { user, calls } = setup({
      files: true,
      routes: {
        "GET /api/files": () => json({ files: [{ id: "f9", name: "plan.pdf", size: 1, type: "application/pdf", created_at: "2026-01-01T00:00:00Z" }], used_bytes: 0, max_total_bytes: 1, max_file_bytes: 1 }),
        "POST /api/rows/r1/files/f1": () => new Response(null, { status: 204 }),
      },
    });
    await user.type(await screen.findByRole("textbox", { name: "Write a comment" }), "Half");
    await user.click(screen.getByRole("button", { name: "Change Files" }));
    await user.selectOptions(await screen.findByLabelText("Choose a file to attach"), "f9");
    await user.click(screen.getByRole("button", { name: "Attach the file" }));
    await waitFor(() => expect(calls.filter((call) => call.route === "GET /api/rows/r1")).toHaveLength(2));
    expect(screen.getByRole("textbox", { name: "Write a comment" })).toHaveValue("Half");
  });
});
