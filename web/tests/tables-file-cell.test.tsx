import { cleanup, fireEvent, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, test, vi } from "vitest";
import { Editor } from "@/components/tables/editors";
import { LinkNames } from "@/components/tables/link-names";
import type { Book, BookTable, TableColumn } from "@/lib/api";
import * as files from "@/lib/files";
import { config, json, open } from "./server";

vi.mock("@/lib/files", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/lib/files")>()),
  put: vi.fn(() => Promise.resolve()),
}));

const on = { "GET /api/config": () => json({ ...config, files: true }) };
const noContent = () => new Response(null, { status: 204 });
const started = () => json({ file: { id: "f1", name: "plan.pdf", size: 3, type: "application/pdf", created_at: "2026-12-31T00:00:00Z" }, upload: { url: "https://store.example/put", headers: {} } }, 201);
const pdf = () => new File(["abc"], "plan.pdf", { type: "application/pdf" });
const attachment: TableColumn = { id: "c1", title: "Plan", kind: "file", options: {} };
const tasks: BookTable = { id: "t1", title: "Tasks", rows: 1, columns: [attachment], views: [] };
const projects: BookTable = { id: "t2", title: "Projects", rows: 1, columns: [{ id: "p1", title: "Name", kind: "text", options: {} }], views: [] };
const book: Book = { id: "b1", title: "Plan", colour: "blue", archived: false, team_id: "t1", role: "member", people: [], tables: [tasks, projects] };
const ctx = { zone: "UTC", people: [], family: () => "text" as const };

function editor(column: TableColumn, value: unknown, changed = vi.fn(), commit = vi.fn(), cancel = vi.fn()) {
  return (
    <Editor
      book={book}
      rowId="r1"
      column={column}
      value={value}
      ctx={ctx}
      act={async (change) => {
        await change();
        return true;
      }}
      commit={commit}
      cancel={cancel}
      changed={changed}
    />
  );
}

beforeEach(() => {
  vi.clearAllMocks();
  vi.mocked(files.put).mockResolvedValue(undefined);
});

afterEach(() => {
  vi.restoreAllMocks();
});

describe("a file cell", () => {
  test("uploads a new file, attaches it to the row, and says the row changed", async () => {
    const changed = vi.fn();
    const calls = open(editor(attachment, [], changed), {
      ...on,
      "GET /api/files": () => json({ files: [], used_bytes: 0, max_total_bytes: 1, max_file_bytes: 1 }),
      "POST /api/files": started,
      "POST /api/files/f1/finish": noContent,
      "POST /api/rows/r1/files/c1": noContent,
    });
    await userEvent.upload(await screen.findByLabelText("Upload a new file"), pdf());
    await userEvent.click(screen.getByRole("button", { name: "Upload and attach the file" }));
    await vi.waitFor(() => expect(changed).toHaveBeenCalled());
    expect(calls.find((call) => call.route === "POST /api/files")?.body).toEqual({ name: "plan.pdf", size: 3, type: "application/pdf" });
    expect(files.put).toHaveBeenCalledWith({ url: "https://store.example/put", headers: {} }, expect.any(File), expect.any(Function), expect.any(AbortSignal));
    expect(calls.find((call) => call.route === "POST /api/rows/r1/files/c1")?.body).toEqual({ file_id: "f1" });
  });

  test("a file uploaded but not attached is attached again without uploading it", async () => {
    const changed = vi.fn();
    const calls = open(editor(attachment, [], changed), {
      ...on,
      "GET /api/files": () => json({ files: [], used_bytes: 0, max_total_bytes: 1, max_file_bytes: 1 }),
      "POST /api/files": started,
      "POST /api/files/f1/finish": noContent,
      "POST /api/rows/r1/files/c1": [() => json({ detail: "The row has no room." }, 422), noContent],
    });
    await userEvent.upload(await screen.findByLabelText("Upload a new file"), pdf());
    await userEvent.click(screen.getByRole("button", { name: "Upload and attach the file" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("The row has no room. It is still in your files.");
    await userEvent.click(screen.getByRole("button", { name: "Upload and attach the file" }));
    await vi.waitFor(() => expect(changed).toHaveBeenCalled());
    expect(calls.filter((call) => call.route === "POST /api/files")).toHaveLength(1);
    expect(calls.filter((call) => call.route === "POST /api/rows/r1/files/c1")).toHaveLength(2);
  });

  test("a refused upload frees the space it took and says why", async () => {
    vi.mocked(files.put).mockRejectedValue(new Error("The storage refused the upload. Try again."));
    const calls = open(editor(attachment, []), {
      ...on,
      "GET /api/files": () => json({ files: [], used_bytes: 0, max_total_bytes: 1, max_file_bytes: 1 }),
      "POST /api/files": started,
      "DELETE /api/files/f1": noContent,
    });
    await userEvent.upload(await screen.findByLabelText("Upload a new file"), pdf());
    await userEvent.click(screen.getByRole("button", { name: "Upload and attach the file" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("The storage refused the upload. Try again.");
    expect(calls.some((call) => call.route === "DELETE /api/files/f1")).toBe(true);
    expect(calls.some((call) => call.route === "POST /api/rows/r1/files/c1")).toBe(false);
  });

  test("the upload button waits for a file to be chosen", async () => {
    open(editor(attachment, []), { ...on, "GET /api/files": () => json({ files: [], used_bytes: 0, max_total_bytes: 1, max_file_bytes: 1 }) });
    expect(await screen.findByRole("button", { name: "Upload and attach the file" })).toBeDisabled();
  });

  test("a file cell with files turned off says so", async () => {
    open(editor(attachment, []), { "GET /api/config": () => json({ ...config, files: false }) });
    expect(await screen.findByRole("alert")).toHaveTextContent("Files are turned off.");
  });

  test("a file list that cannot be read says why", async () => {
    open(editor(attachment, []), { ...on, "GET /api/files": () => json({ detail: "Files are busy." }, 500) });
    expect(await screen.findByRole("alert")).toHaveTextContent("Files are busy.");
  });
});

describe("the other editors", () => {
  test("a long text is saved with Control and Enter, and a Tab saves with a step back", async () => {
    const commit = vi.fn();
    const notes: TableColumn = { id: "c2", title: "Notes", kind: "long_text", options: {} };
    open(editor(notes, "old", vi.fn(), commit), on);
    const box = await screen.findByRole("textbox", { name: "Notes" });
    fireEvent.change(box, { target: { value: "new" } });
    fireEvent.keyDown(box, { key: "Enter" });
    expect(commit).not.toHaveBeenCalled();
    fireEvent.keyDown(box, { key: "Enter", ctrlKey: true });
    expect(commit.mock.calls[0][0]).toBe("new");
  });

  test("a Tab with Shift saves and steps back", async () => {
    const commit = vi.fn();
    open(editor({ id: "c2", title: "Notes", kind: "text", options: {} }, "old", vi.fn(), commit), on);
    const field = await screen.findByRole("textbox", { name: "Notes" });
    fireEvent.change(field, { target: { value: "new" } });
    fireEvent.keyDown(field, { key: "Tab", shiftKey: true });
    expect(commit).toHaveBeenCalledWith("new", [0, -1]);
  });

  test("a date with a time is typed in the zone and saved as a moment", async () => {
    const commit = vi.fn();
    open(editor({ id: "c3", title: "Due", kind: "date", options: { time: true } }, "2026-07-01T09:00:00.000Z", vi.fn(), commit), on);
    const field = await screen.findByLabelText("Due");
    expect(field).toHaveAttribute("type", "datetime-local");
    expect(field).toHaveValue("2026-07-01T09:00");
    fireEvent.change(field, { target: { value: "2026-07-02T10:00" } });
    fireEvent.keyDown(field, { key: "Enter" });
    expect(commit).toHaveBeenCalledWith("2026-07-02T10:00:00.000Z", undefined);
  });

  test("a date is a day field, and Escape cancels it", async () => {
    const commit = vi.fn();
    const cancel = vi.fn();
    open(editor({ id: "c3", title: "Due", kind: "date", options: {} }, "2026-07-01", vi.fn(), commit, cancel), on);
    const field = await screen.findByLabelText("Due");
    expect(field).toHaveAttribute("type", "date");
    fireEvent.keyDown(field, { key: "Escape" });
    expect(cancel).toHaveBeenCalled();
    expect(commit).not.toHaveBeenCalled();
  });

  test("a date that is left empty and Tabbed past is saved as empty, with a step", async () => {
    const commit = vi.fn();
    open(editor({ id: "c3", title: "Due", kind: "date", options: {} }, "2026-07-01", vi.fn(), commit), on);
    const field = await screen.findByLabelText("Due");
    fireEvent.change(field, { target: { value: "" } });
    fireEvent.keyDown(field, { key: "Tab" });
    expect(commit).toHaveBeenCalledWith(null, [0, 1]);
  });

  test("a rating can be cleared", async () => {
    const commit = vi.fn();
    open(editor({ id: "c4", title: "Stars", kind: "rating", options: {} }, 3, vi.fn(), commit), on);
    await userEvent.selectOptions(await screen.findByRole("combobox", { name: "Stars" }), "No rating");
    expect(commit).toHaveBeenCalledWith(null);
  });

  test("a linked row that is unticked is taken away when Done is pressed", async () => {
    const commit = vi.fn();
    const link: TableColumn = { id: "c9", title: "Projects", kind: "link", options: { table: "t2" } };
    open(editor(link, { rows: [{ id: "p7", name: "Site" }], total: 1 }, vi.fn(), commit), on);
    await userEvent.click(await screen.findByRole("checkbox", { name: "Site" }));
    await userEvent.click(screen.getByRole("button", { name: "Done" }));
    expect(commit).toHaveBeenCalledWith({ add: [], remove: ["p7"] });
  });
});

describe("a link cell", () => {
  test("each linked row is a link to that row in its table, with ?row=", async () => {
    const link: TableColumn = { id: "c9", title: "Projects", kind: "link", options: { table: "t2" } };
    open(<LinkNames book={book} column={link} value={{ rows: [{ id: "p7", name: "Site" }, { id: "p8", name: "" }], total: 2 }} />);
    const site = await screen.findByRole("link", { name: "Site" });
    expect(site).toHaveAttribute("href", "/tables/b1?table=t2&row=p7");
    expect(screen.getByRole("link", { name: "Untitled row" })).toHaveAttribute("href", "/tables/b1?table=t2&row=p8");
    expect(document.body).toHaveTextContent("Site, Untitled row");
  });

  test("clicking a linked row opens it without reaching the cell around it", async () => {
    const link: TableColumn = { id: "c9", title: "Projects", kind: "link", options: { table: "t2" } };
    const cellClick = vi.fn();
    open(
      <div onClick={cellClick}>
        <LinkNames book={book} column={link} value={{ rows: [{ id: "p7", name: "Site" }], total: 1 }} />
      </div>,
    );
    fireEvent.click(await screen.findByRole("link", { name: "Site" }));
    expect(cellClick).not.toHaveBeenCalled();
  });

  test("a link cell with no rows shows no link", async () => {
    const link: TableColumn = { id: "c9", title: "Projects", kind: "link", options: { table: "t2" } };
    open(<><LinkNames book={book} column={link} value={{ rows: [], total: 0 }} /><p>Ready</p></>);
    await screen.findByText("Ready");
    expect(screen.queryByRole("link")).not.toBeInTheDocument();
  });
});

describe("the editors of each kind", () => {
  const accept = async (change: () => Promise<unknown>) => {
    await change();
    return true;
  };
  const refuse = async () => false;

  function kind(column: TableColumn, value: unknown, act: (change: () => Promise<unknown>) => Promise<boolean> = accept, owner: Book = book) {
    const commit = vi.fn();
    const cancel = vi.fn();
    const calls = open(<Editor book={owner} rowId="r1" column={column} value={value} ctx={ctx} act={act} commit={commit} cancel={cancel} changed={vi.fn()} />, {
      ...on,
      "POST /api/columns/s1": () => json({}),
    });
    return { commit, cancel, calls };
  }

  const due: TableColumn = { id: "d1", title: "Due", kind: "date", options: {} };
  const pick: TableColumn = { id: "s1", title: "Status", kind: "choice", options: { choices: [{ id: "x1", name: "Doing", colour: "blue" }] } };

  test("an empty text cell opens empty, and is saved once even when it is left after Enter", async () => {
    const user = userEvent.setup();
    const name: TableColumn = { id: "n1", title: "Name", kind: "text", options: {} };
    const { commit } = kind(name, null);
    const input = await screen.findByRole("textbox", { name: "Name" });
    expect(input).toHaveValue("");
    await user.type(input, "Ada{Enter}");
    fireEvent.blur(input);
    expect(commit).toHaveBeenCalledTimes(1);
    expect(commit).toHaveBeenCalledWith("Ada", undefined);
  });

  test.each([
    ["number", "text"],
    ["email", "email"],
    ["url", "url"],
    ["phone", "tel"],
  ])("a %s cell is typed as %s", async (kindName, type) => {
    kind({ id: "x1", title: "Field", kind: kindName as TableColumn["kind"], options: {} }, "1");
    expect(await screen.findByRole("textbox", { name: "Field" })).toHaveAttribute("type", type);
  });

  test("a number cell is read with a decimal keyboard", async () => {
    kind({ id: "a1", title: "Amount", kind: "number", options: {} }, "12.5");
    expect(await screen.findByRole("textbox", { name: "Amount" })).toHaveAttribute("inputmode", "decimal");
  });

  test("an empty date opens empty, and leaving it saves it", async () => {
    const empty = kind(due, null);
    expect(await screen.findByLabelText("Due")).toHaveValue("");
    fireEvent.blur(screen.getByLabelText("Due"));
    expect(empty.commit).toHaveBeenCalledWith(null, undefined);
  });

  test("leaving a date saves it, and a date ended by Enter is not saved again", async () => {
    const user = userEvent.setup();
    const { commit } = kind(due, "2026-12-31");
    const input = await screen.findByLabelText("Due");
    await user.keyboard("{Enter}");
    fireEvent.blur(input);
    expect(commit).toHaveBeenCalledTimes(1);
    expect(commit).toHaveBeenCalledWith("2026-12-31", undefined);
  });

  test("Shift and Tab save a date and step back, and another key does nothing", async () => {
    const user = userEvent.setup();
    const { commit } = kind(due, "2026-12-31");
    await user.keyboard("a");
    expect(commit).not.toHaveBeenCalled();
    await user.keyboard("{Shift>}{Tab}{/Shift}");
    expect(commit).toHaveBeenCalledWith("2026-12-31", [0, -1]);
  });

  test("a box is ticked and saved, and Escape cancels it", async () => {
    const user = userEvent.setup();
    const box: TableColumn = { id: "k1", title: "Ticked", kind: "checkbox", options: {} };
    const { commit, cancel } = kind(box, false);
    await user.click(await screen.findByRole("checkbox", { name: "Ticked" }));
    expect(commit).toHaveBeenCalledWith(true);
    await user.keyboard("a");
    expect(cancel).not.toHaveBeenCalled();
    await user.keyboard("{Escape}");
    expect(cancel).toHaveBeenCalledTimes(1);
  });

  test("a choice is picked from its list, and Escape cancels the choice", async () => {
    const user = userEvent.setup();
    const { commit, cancel } = kind(pick, null);
    await user.keyboard("a");
    expect(cancel).not.toHaveBeenCalled();
    await user.keyboard("{Escape}");
    expect(cancel).toHaveBeenCalledTimes(1);
    await user.selectOptions(screen.getByRole("combobox", { name: "Status" }), "x1");
    expect(commit).toHaveBeenCalledWith("x1");
  });

  test("a new choice is made in the colour chosen, and keeps its name when the server refuses", async () => {
    const user = userEvent.setup();
    const made = kind(pick, null);
    await user.type(await screen.findByRole("textbox", { name: "New choice for Status" }), "Later");
    await user.selectOptions(screen.getByRole("combobox", { name: "Colour of the new choice" }), "green");
    await user.click(screen.getByRole("button", { name: "Make the choice" }));
    await vi.waitFor(() => expect(made.calls.some((call) => call.route === "POST /api/columns/s1")).toBe(true));
    expect(made.calls.find((call) => call.route === "POST /api/columns/s1")!.body).toEqual({ options: { choices: [{ id: "x1", name: "Doing", colour: "blue" }, { name: "Later", colour: "green" }] } });

    cleanup();
    kind(pick, null, refuse);
    await user.type(await screen.findByRole("textbox", { name: "New choice for Status" }), "Later");
    await user.click(screen.getByRole("button", { name: "Make the choice" }));
    expect(screen.getByRole("textbox", { name: "New choice for Status" })).toHaveValue("Later");
  });

  test("a choices cell ticks and unticks its choices, and saves the list", async () => {
    const user = userEvent.setup();
    const tags: TableColumn = {
      id: "g1",
      title: "Tags",
      kind: "choices",
      options: { choices: [{ id: "x1", name: "Doing", colour: "blue" }, { id: "x2", name: "Done", colour: "green" }] },
    };
    const { commit } = kind(tags, ["x1"]);
    await user.click(await screen.findByRole("checkbox", { name: "Done" }));
    await user.click(screen.getByRole("checkbox", { name: "Doing" }));
    await user.click(screen.getByRole("button", { name: "Done" }));
    expect(commit).toHaveBeenCalledWith(["x2"]);
  });

  test("a person without a name is listed as Team member", async () => {
    const who: TableColumn = { id: "p1", title: "Owner", kind: "person", options: {} };
    kind(who, null, accept, { ...book, people: [{ user_id: "u9", name: null, email: "bob@example.com", role: "member" }] });
    expect(await screen.findByRole("option", { name: "Team member" })).toBeInTheDocument();
  });

  test("a choices cell with no value starts with nothing ticked, and Done saves nothing", async () => {
    const user = userEvent.setup();
    const tags: TableColumn = { id: "g2", title: "Tags", kind: "choices", options: { choices: [{ id: "x1", name: "Doing", colour: "blue" }] } };
    const { commit } = kind(tags, null);
    expect(await screen.findByRole("checkbox", { name: "Doing" })).not.toBeChecked();
    await user.click(screen.getByRole("button", { name: "Done" }));
    expect(commit).toHaveBeenCalledWith(null);
  });

  test("a person is picked, and Escape cancels the person", async () => {
    const user = userEvent.setup();
    const who: TableColumn = { id: "p1", title: "Owner", kind: "person", options: {} };
    const { cancel } = kind(who, null);
    await user.keyboard("a");
    expect(cancel).not.toHaveBeenCalled();
    await user.keyboard("{Escape}");
    expect(cancel).toHaveBeenCalledTimes(1);
  });

  test("a rating is picked, and Escape cancels the rating", async () => {
    const user = userEvent.setup();
    const stars: TableColumn = { id: "r1", title: "Stars", kind: "rating", options: {} };
    const { commit, cancel } = kind(stars, null);
    await user.keyboard("a");
    expect(cancel).not.toHaveBeenCalled();
    await user.keyboard("{Escape}");
    expect(cancel).toHaveBeenCalledTimes(1);
    await user.selectOptions(screen.getByRole("combobox", { name: "Stars" }), "3");
    expect(commit).toHaveBeenCalledWith(3);
  });

  test("a ticked box is unticked and saved as empty", async () => {
    const user = userEvent.setup();
    const { commit } = kind({ id: "k1", title: "Ticked", kind: "checkbox", options: {} }, true);
    await user.click(await screen.findByRole("checkbox", { name: "Ticked" }));
    expect(commit).toHaveBeenCalledWith(null);
  });

  test("a choice is cleared with No choice", async () => {
    const user = userEvent.setup();
    const { commit } = kind(pick, "x1");
    await user.selectOptions(await screen.findByRole("combobox", { name: "Status" }), "No choice");
    expect(commit).toHaveBeenCalledWith(null);
  });

  test("a link cell with no rows saves nothing when Done is pressed", async () => {
    const user = userEvent.setup();
    const link: TableColumn = { id: "c9", title: "Projects", kind: "link", options: { table: "t2" } };
    const { commit, cancel } = kind(link, null);
    await user.click(await screen.findByRole("button", { name: "Done" }));
    expect(commit).not.toHaveBeenCalled();
    expect(cancel).toHaveBeenCalledTimes(1);
  });
});

describe("the file editor's failures and progress", () => {
  const listed = () => json({ files: [{ id: "f2", name: "notes.pdf", size: 3, type: "application/pdf", created_at: "2026-12-31T00:00:00Z" }], used_bytes: 3, max_total_bytes: 1, max_file_bytes: 1 });
  const none = () => json({ files: [], used_bytes: 0, max_total_bytes: 1, max_file_bytes: 1 });

  test("a cell with no value lists no files", async () => {
    open(editor(attachment, null), { ...on, "GET /api/files": none });
    expect(await screen.findByLabelText("Upload a new file")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /^Download/ })).toBeNull();
  });

  test("a file that cannot be attached says why", async () => {
    const user = userEvent.setup();
    open(editor(attachment, []), { ...on, "GET /api/files": listed, "POST /api/rows/r1/files/c1": () => json({ detail: "The row has no room." }, 422) });
    await screen.findByRole("option", { name: "notes.pdf" });
    await user.selectOptions(screen.getByLabelText("Choose a file to attach"), "f2");
    await user.click(screen.getByRole("button", { name: "Attach the file" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("The row has no room.");
  });

  test("a file that cannot be removed says why", async () => {
    const user = userEvent.setup();
    open(editor(attachment, [{ id: "f9", name: "old.pdf" }]), { ...on, "GET /api/files": none, "DELETE /api/rows/r1/files/c1/f9": () => json({ detail: "The row is locked." }, 423) });
    await user.click(await screen.findByRole("button", { name: "Remove old.pdf from this row" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("The row is locked.");
  });

  test("a file that cannot be downloaded says why", async () => {
    const user = userEvent.setup();
    open(editor(attachment, [{ id: "f9", name: "old.pdf" }]), { ...on, "GET /api/files": none, "GET /api/rows/r1/files/c1/f9/download": () => json({ detail: "The file is gone." }, 404) });
    await user.click(await screen.findByRole("button", { name: "Download old.pdf" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("The file is gone.");
  });

  test("a refused upload says why, even when its space cannot be freed", async () => {
    const user = userEvent.setup();
    vi.mocked(files.put).mockRejectedValue(new Error("The storage refused the upload. Try again."));
    open(editor(attachment, []), { ...on, "GET /api/files": none, "POST /api/files": started, "DELETE /api/files/f1": () => json({ detail: "Busy." }, 500) });
    await user.upload(await screen.findByLabelText("Upload a new file"), pdf());
    await user.click(screen.getByRole("button", { name: "Upload and attach the file" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("The storage refused the upload. Try again.");
  });

  test("the upload shows its progress until it is done", async () => {
    const user = userEvent.setup();
    let finish = () => {};
    const changed = vi.fn();
    vi.mocked(files.put).mockImplementation((_upload, _file, progress) => {
      progress(40);
      return new Promise<void>((done) => {
        finish = done;
      });
    });
    open(editor(attachment, [], changed), { ...on, "GET /api/files": none, "POST /api/files": started, "POST /api/files/f1/finish": noContent, "POST /api/rows/r1/files/c1": noContent });
    await user.upload(await screen.findByLabelText("Upload a new file"), pdf());
    await user.click(screen.getByRole("button", { name: "Upload and attach the file" }));
    expect(await screen.findByRole("progressbar", { name: "Upload progress" })).toHaveAttribute("value", "40");
    finish();
    await vi.waitFor(() => expect(changed).toHaveBeenCalled());
    expect(screen.queryByRole("progressbar")).toBeNull();
  });
});
