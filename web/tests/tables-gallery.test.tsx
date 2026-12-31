import { act, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useState } from "react";
import { afterEach, describe, expect, test, vi } from "vitest";
import { GalleryView } from "@/components/tables/gallery-view";
import type { Book, BookTable, TableRow, TableView } from "@/lib/api";
import { contextOf } from "@/lib/tables";
import { json, open } from "./server";
import { draftOf } from "@/lib/table-filter";

const columns: BookTable["columns"] = [
  { id: "n1", title: "Name", kind: "text", options: {} },
  { id: "f1", title: "Pictures", kind: "file", options: {} },
  { id: "a1", title: "Amount", kind: "number", options: { decimals: 0, sign: "" } },
];
const table: BookTable = { id: "t1", title: "Photos", rows: 3, columns, views: [] };
const book: Book = { id: "b1", title: "Plan", colour: "blue", archived: false, team_id: "t", role: "viewer", people: [], tables: [table] };
const ctx = contextOf(book, "UTC");
const view: TableView = { id: "v1", title: "Gallery", kind: "gallery", options: { cover: "f1" }, shared: null };

const rows: TableRow[] = [
  { id: "r1", cells: { n1: "Sunset", f1: [{ id: "f9", name: "sun.png" }, { id: "f10", name: "notes.pdf" }], a1: 4 } },
  { id: "r2", cells: { n1: "Desk", f1: [{ id: "f11", name: "desk.pdf" }], a1: null } },
  { id: "r3", cells: { n1: "Empty", f1: [], a1: null } },
];
const answer = () => json({ rows, total: rows.length, next: null });

afterEach(() => {
  vi.restoreAllMocks();
});

type Answers = (() => Response) | (() => Response)[];

function setup(routes: Record<string, Answers> = {}, options: { filter?: object; rowsAnswer?: Answers } = {}) {
  const opened = vi.fn();
  const shown = options.filter ? { ...view, options: { ...view.options, filter: options.filter } } : view;
  const calls = open(<GalleryView table={table} view={shown} ctx={ctx} version={0} open={opened} draft={draftOf(shown)} search="" />, {
    "POST /api/tables/t1/query": options.rowsAnswer ?? answer,
    "GET /api/rows/r1/files/f1/f9/download": () => json({ url: "https://files.example/sun.png" }),
    ...routes,
  });
  return { calls, opened, user: userEvent.setup() };
}

const queries = (calls: ReturnType<typeof setup>["calls"]) => calls.filter((call) => call.route === "POST /api/tables/t1/query");

describe("the gallery", () => {
  test("shows the first image of each cover with its name, and the cells of the view", async () => {
    setup();
    expect(await screen.findByRole("img", { name: "sun.png" })).toHaveAttribute("src", "https://files.example/sun.png");
    expect(screen.getByRole("button", { name: "Sunset" })).toBeInTheDocument();
    expect(screen.getAllByText("Amount")).toHaveLength(3);
    expect(screen.queryByText("notes.pdf")).toBeNull();
  });

  test("a card with no image in its cover has no picture", async () => {
    setup();
    await screen.findByRole("img", { name: "sun.png" });
    const desk = screen.getByRole("button", { name: "Desk" }).closest("li") as HTMLElement;
    expect(within(desk).queryByRole("img")).toBeNull();
    expect(within(desk).queryByText("desk.pdf")).toBeNull();
  });

  test("when the picture cannot be read, its name shows as the text", async () => {
    setup({ "GET /api/rows/r1/files/f1/f9/download": () => json({ detail: "Could not reach storage." }, 502) });
    expect(await screen.findByText("sun.png")).toBeInTheDocument();
    expect(screen.queryByRole("img")).toBeNull();
  });

  test("a card opens its row", async () => {
    const { opened, user } = setup();
    await user.click(await screen.findByRole("button", { name: "Sunset" }));
    expect(opened).toHaveBeenCalledWith("r1", ["r1", "r2", "r3"]);
  });

  test("reads the view's filter and sort", async () => {
    const filter = { all: [{ column: "a1", op: ">", value: "1" }] };
    const { calls } = setup({}, { filter });
    await screen.findByRole("button", { name: "Sunset" });
    expect((queries(calls)[0].body as { filter: unknown }).filter).toEqual(filter);
  });

  test("says when there are no rows", async () => {
    setup({}, { rowsAnswer: () => json({ rows: [], total: 0, next: null }) });
    expect(await screen.findByText("No rows to show.")).toBeInTheDocument();
  });

  test("More reads the next page", async () => {
    const more = [() => json({ rows: [rows[0]], total: 2, next: { sort: [], position: 1, id: "r1" } }), () => json({ rows: [rows[1]], total: 2, next: null })];
    const { calls, user } = setup({}, { rowsAnswer: more });
    await user.click(await screen.findByRole("button", { name: "More" }));
    expect(await screen.findByRole("button", { name: "Desk" })).toBeInTheDocument();
    expect(queries(calls)).toHaveLength(2);
  });

  test("a card with no name says Untitled row", async () => {
    setup({}, { rowsAnswer: () => json({ rows: [{ id: "r4", cells: { n1: null, f1: [], a1: null } }], total: 1, next: null }) });
    expect(await screen.findByRole("button", { name: "Untitled row" })).toBeInTheDocument();
  });

  test("an older picture never replaces the picture of a card whose cover has changed", async () => {
    const user = userEvent.setup();
    let answerOld: (value: Response) => void = () => undefined;
    const swapped = [{ id: "r1", cells: { n1: "Sunset", f1: [{ id: "f8", name: "sun-2.png" }], a1: 4 } }];
    const draft = draftOf(view);
    function Refreshing() {
      const [version, setVersion] = useState(0);
      return (
        <>
          <button onClick={() => setVersion(version + 1)}>Refresh</button>
          <GalleryView table={table} view={view} ctx={ctx} version={version} open={vi.fn()} draft={draft} search="" />
        </>
      );
    }
    open(<Refreshing />, {
      "POST /api/tables/t1/query": [() => json({ rows: [rows[0]], total: 1, next: null }), () => json({ rows: swapped, total: 1, next: null })],
      "GET /api/rows/r1/files/f1/f9/download": () =>
        new Promise<Response>((resolve) => {
          answerOld = resolve;
        }),
      "GET /api/rows/r1/files/f1/f8/download": () => json({ url: "https://files.example/new.png" }),
    });
    await screen.findByRole("button", { name: "Sunset" });
    await user.click(screen.getByRole("button", { name: "Refresh" }));
    expect(await screen.findByRole("img", { name: "sun-2.png" })).toHaveAttribute("src", "https://files.example/new.png");
    await act(async () => answerOld(json({ url: "https://files.example/sun.png" })));
    expect(screen.getByRole("img", { name: "sun-2.png" })).toHaveAttribute("src", "https://files.example/new.png");
  });

  test("a failed read says why", async () => {
    setup({}, { rowsAnswer: () => json({ detail: "That page link is not valid." }, 422) });
    expect(await screen.findByRole("alert")).toHaveTextContent("That page link is not valid.");
  });
});
