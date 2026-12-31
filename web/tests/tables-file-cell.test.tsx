import { screen } from "@testing-library/react";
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

function editor(column: TableColumn, value: unknown, changed = vi.fn()) {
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
      commit={vi.fn()}
      cancel={vi.fn()}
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
});

describe("a link cell", () => {
  test("each linked row is a link to that row in its table, with ?row=", () => {
    const link: TableColumn = { id: "c9", title: "Projects", kind: "link", options: { table: "t2" } };
    open(<LinkNames book={book} column={link} value={{ rows: [{ id: "p7", name: "Site" }, { id: "p8", name: "" }], total: 2 }} />);
    const site = screen.getByRole("link", { name: "Site" });
    expect(site).toHaveAttribute("href", "/tables/b1?table=t2&row=p7");
    expect(screen.getByRole("link", { name: "Untitled row" })).toHaveAttribute("href", "/tables/b1?table=t2&row=p8");
    expect(screen.getByText(", ")).toBeInTheDocument();
  });

  test("a link cell with no rows shows no link", () => {
    const link: TableColumn = { id: "c9", title: "Projects", kind: "link", options: { table: "t2" } };
    open(<LinkNames book={book} column={link} value={{ rows: [], total: 0 }} />);
    expect(screen.queryByRole("link")).not.toBeInTheDocument();
  });
});
