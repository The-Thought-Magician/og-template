import { act, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useState } from "react";
import { describe, expect, test } from "vitest";
import { useBook } from "@/components/tables/use-book";
import { useRows } from "@/components/tables/use-rows";
import { api, type Book, type TablePage } from "@/lib/api";
import { json, open } from "./server";

const book = (title: string): Book => ({ id: "b1", title, colour: "blue", archived: false, team_id: "t1", role: "member", people: [], tables: [] });

function BookProbe({ id }: { id: string }) {
  const state = useBook(id);
  return (
    <div>
      <p>{state.book ? state.book.title : "none"}</p>
      <p>{state.missing ? "missing" : "present"}</p>
      {state.news && <p role="status">{state.news}</p>}
      {state.error && <p role="alert">{state.error}</p>}
      <p>{`version ${state.version}`}</p>
      <button onClick={() => state.act(() => api("POST", `/api/books/${id}`, { title: "Renamed" }), "Saved.")}>Save</button>
      <button onClick={() => state.act(() => api("POST", `/api/books/${id}`, { title: "Renamed" }))}>Save quietly</button>
    </div>
  );
}

describe("useBook", () => {
  test("reads the book and shows it", async () => {
    const calls = open(<BookProbe id="b1" />, { "GET /api/books/b1": () => json(book("Plan")) });
    expect(await screen.findByText("Plan")).toBeInTheDocument();
    expect(screen.getByText("version 1")).toBeInTheDocument();
    expect(calls.map((call) => call.route)).toContain("GET /api/books/b1");
  });

  test("says missing for a book that is not there", async () => {
    open(<BookProbe id="b1" />, { "GET /api/books/b1": () => json({ detail: "No." }, 404) });
    expect(await screen.findByText("missing")).toBeInTheDocument();
  });

  test("shows a read error with its sentence", async () => {
    open(<BookProbe id="b1" />, { "GET /api/books/b1": () => json({ detail: "The server is busy." }, 500) });
    expect(await screen.findByRole("alert")).toHaveTextContent("The server is busy.");
  });

  test("shows the sentence of an unreadable answer", async () => {
    open(<BookProbe id="b1" />, { "GET /api/books/b1": () => new Response("nope", { status: 500 }) });
    expect(await screen.findByRole("alert")).toHaveTextContent("The server sent an answer the app could not read.");
  });

  test("a change says done and reads the book again", async () => {
    const user = userEvent.setup();
    const calls = open(<BookProbe id="b1" />, {
      "GET /api/books/b1": [() => json(book("Plan")), () => json(book("Renamed"))],
      "POST /api/books/b1": () => new Response(null, { status: 204 }),
    });
    await user.click(await screen.findByRole("button", { name: "Save" }));
    expect(await screen.findByRole("status")).toHaveTextContent("Saved.");
    expect(await screen.findByText("Renamed")).toBeInTheDocument();
    expect(calls.filter((call) => call.route === "GET /api/books/b1")).toHaveLength(2);
  });

  test("a change without a sentence says nothing", async () => {
    const user = userEvent.setup();
    const calls = open(<BookProbe id="b1" />, {
      "GET /api/books/b1": [() => json(book("Plan")), () => json(book("Plan"))],
      "POST /api/books/b1": () => new Response(null, { status: 204 }),
    });
    await user.click(await screen.findByRole("button", { name: "Save quietly" }));
    await waitFor(() => expect(calls.filter((call) => call.route === "GET /api/books/b1")).toHaveLength(2));
    expect(screen.queryByRole("status")).not.toBeInTheDocument();
  });

  test("a failed change shows its sentence and reads again", async () => {
    const user = userEvent.setup();
    open(<BookProbe id="b1" />, {
      "GET /api/books/b1": () => json(book("Plan")),
      "POST /api/books/b1": () => json({ detail: "The title is too long." }, 422),
    });
    await user.click(await screen.findByRole("button", { name: "Save" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("The title is too long.");
    expect(screen.queryByRole("status")).not.toBeInTheDocument();
  });

  test("reads again when the page is shown again, and not when hidden", async () => {
    const calls = open(<BookProbe id="b1" />, { "GET /api/books/b1": () => json(book("Plan")) });
    await screen.findByText("Plan");
    Object.defineProperty(document, "visibilityState", { configurable: true, value: "hidden" });
    await act(async () => document.dispatchEvent(new Event("visibilitychange")));
    Object.defineProperty(document, "visibilityState", { configurable: true, value: "visible" });
    await act(async () => document.dispatchEvent(new Event("visibilitychange")));
    expect(calls.filter((call) => call.route === "GET /api/books/b1")).toHaveLength(2);
  });

  test("an older reading of the book never replaces a newer one", async () => {
    const user = userEvent.setup();
    let answerFirst: (value: Response) => void = () => undefined;
    open(<BookProbe id="b1" />, {
      "GET /api/books/b1": [
        () =>
          new Promise<Response>((resolve) => {
            answerFirst = resolve;
          }),
        () => json(book("Newer")),
      ],
      "POST /api/books/b1": () => new Response(null, { status: 204 }),
    });
    await user.click(await screen.findByRole("button", { name: "Save quietly" }));
    expect(await screen.findByText("Newer")).toBeInTheDocument();
    await act(async () => answerFirst(json(book("Older"))));
    expect(screen.getByText("Newer")).toBeInTheDocument();
    expect(screen.queryByText("Older")).not.toBeInTheDocument();
  });
});

const page =(ids: string[], next: TablePage["next"]): TablePage => ({ rows: ids.map((id) => ({ id, cells: { c1: `v${id}` } })), total: 3, next });
const cursor = { sort: [], position: 1, id: "r1" };

function RowsProbe({ options = {}, search = "" }: { options?: Record<string, unknown>; search?: string }) {
  const [refresh, setRefresh] = useState(0);
  const rows = useRows("t1", options, search, refresh);
  return (
    <div>
      <p>{rows.rows.map((row) => `${row.id}=${String(row.cells.c1)}`).join(" ")}</p>
      <p>{`total ${rows.total}`}</p>
      <p>{rows.hasMore ? "more" : "all"}</p>
      {rows.error && <p role="alert">{rows.error}</p>}
      {rows.news && <p role="status">{rows.news}</p>}
      <button onClick={() => setRefresh(refresh + 1)}>Again</button>
      <button onClick={() => void rows.more()}>More</button>
      <button onClick={() => rows.edit([{ id: "r1", cells: { c1: "new" } }], "Saved.")}>Edit</button>
      <button onClick={() => rows.edit([{ id: "r1", cells: { c1: "new" } }], "", false)}>Edit without showing</button>
      <button onClick={() => rows.remove(["r1"], "Removed.")}>Remove</button>
      <button onClick={() => rows.remove(["r1"])}>Remove quietly</button>
      <button onClick={() => rows.add(1)}>Add</button>
      <button onClick={() => rows.move("r2", "r1")}>Move</button>
    </div>
  );
}

describe("useRows", () => {
  test("reads a page with the zone, and a second page on demand", async () => {
    const user = userEvent.setup();
    const calls = open(<RowsProbe options={{ filter: { all: [] } }} search="ana" />, {
      "POST /api/tables/t1/query": [() => json(page(["r1"], cursor)), () => json(page(["r2"], null))],
    });
    expect(await screen.findByText("r1=vr1")).toBeInTheDocument();
    expect(screen.getByText("more")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "More" }));
    expect(await screen.findByText("r1=vr1 r2=vr2")).toBeInTheDocument();
    expect(screen.getByText("all")).toBeInTheDocument();
    const first = calls.find((call) => call.route === "POST /api/tables/t1/query")!;
    expect(first.body).toMatchObject({ filter: { all: [] }, search: "ana", limit: 200 });
    expect(typeof (first.body as { zone: string }).zone).toBe("string");
    expect(calls.filter((call) => call.route === "POST /api/tables/t1/query")[1].body).toMatchObject({ after: cursor });
  });

  test("a query without a filter or a search sends neither", async () => {
    const calls = open(<RowsProbe />, { "POST /api/tables/t1/query": () => json(page([], null)) });
    await screen.findByText("total 3");
    const sent = calls.find((call) => call.route === "POST /api/tables/t1/query")!.body as Record<string, unknown>;
    expect(sent).not.toHaveProperty("filter");
    expect(sent).not.toHaveProperty("search");
  });

  test("an older answer never replaces a newer one", async () => {
    const user = userEvent.setup();
    let answerFirst: (value: Response) => void = () => undefined;
    open(<RowsProbe />, {
      "POST /api/tables/t1/query": [
        () =>
          new Promise<Response>((resolve) => {
            answerFirst = resolve;
          }),
        () => json(page(["new"], null)),
      ],
    });
    await user.click(await screen.findByRole("button", { name: "Again" }));
    expect(await screen.findByText("new=vnew")).toBeInTheDocument();
    await act(async () => answerFirst(json(page(["old"], null))));
    expect(screen.getByText("new=vnew")).toBeInTheDocument();
  });

  test("an edit shows at once and is saved with its sentence", async () => {
    const user = userEvent.setup();
    open(<RowsProbe />, {
      "POST /api/tables/t1/query": () => json(page(["r1"], null)),
      "POST /api/tables/t1/rows/change": () => json([{ id: "r1", cells: { c1: "saved" } }]),
    });
    await screen.findByText("r1=vr1");
    await user.click(screen.getByRole("button", { name: "Edit" }));
    expect(await screen.findByText("r1=saved")).toBeInTheDocument();
    expect(screen.getByRole("status")).toHaveTextContent("Saved.");
  });

  test("an edit that is not shown at once still saves", async () => {
    const user = userEvent.setup();
    open(<RowsProbe />, {
      "POST /api/tables/t1/query": () => json(page(["r1"], null)),
      "POST /api/tables/t1/rows/change": () => json([{ id: "r1", cells: { c1: "saved" } }]),
    });
    await screen.findByText("r1=vr1");
    await user.click(screen.getByRole("button", { name: "Edit without showing" }));
    expect(await screen.findByText("r1=saved")).toBeInTheDocument();
  });

  test("a refused edit goes back and says why", async () => {
    const user = userEvent.setup();
    open(<RowsProbe />, {
      "POST /api/tables/t1/query": () => json(page(["r1"], null)),
      "POST /api/tables/t1/rows/change": () => json({ detail: "Row 1, Name: Too long." }, 422),
    });
    await screen.findByText("r1=vr1");
    await user.click(screen.getByRole("button", { name: "Edit" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Row 1, Name: Too long.");
    expect(screen.getByText("r1=vr1")).toBeInTheDocument();
  });

  test("a removal takes the rows away and says so", async () => {
    const user = userEvent.setup();
    open(<RowsProbe />, {
      "POST /api/tables/t1/query": () => json(page(["r1"], null)),
      "POST /api/tables/t1/rows/delete": () => new Response(null, { status: 204 }),
    });
    await screen.findByText("r1=vr1");
    await user.click(screen.getByRole("button", { name: "Remove" }));
    expect(await screen.findByRole("status")).toHaveTextContent("Removed.");
    expect(screen.getByText("total 2")).toBeInTheDocument();
    expect(screen.queryByText("r1=vr1")).not.toBeInTheDocument();
  });

  test("a failed removal shows its sentence and keeps the rows", async () => {
    const user = userEvent.setup();
    open(<RowsProbe />, {
      "POST /api/tables/t1/query": () => json(page(["r1"], null)),
      "POST /api/tables/t1/rows/delete": () => json({ detail: "No." }, 403),
    });
    await screen.findByText("r1=vr1");
    await user.click(screen.getByRole("button", { name: "Remove quietly" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("No.");
    expect(screen.getByText("r1=vr1")).toBeInTheDocument();
  });

  test("an added row or a move reads the rows again", async () => {
    const user = userEvent.setup();
    const calls = open(<RowsProbe />, {
      "POST /api/tables/t1/query": () => json(page(["r1"], null)),
      "POST /api/tables/t1/rows": () => json([{ id: "r9", cells: {} }]),
      "POST /api/rows/r2/move": () => new Response(null, { status: 204 }),
    });
    await screen.findByText("r1=vr1");
    await user.click(screen.getByRole("button", { name: "Add" }));
    await user.click(screen.getByRole("button", { name: "Move" }));
    await waitFor(() => expect(calls.filter((call) => call.route === "POST /api/tables/t1/query")).toHaveLength(3));
  });

  test("a failed add or move shows its sentence", async () => {
    const user = userEvent.setup();
    open(<RowsProbe />, {
      "POST /api/tables/t1/query": () => json(page(["r1"], null)),
      "POST /api/tables/t1/rows": () => json({ detail: "The table is full." }, 409),
      "POST /api/rows/r2/move": () => json({ detail: "Not here." }, 404),
    });
    await screen.findByText("r1=vr1");
    await user.click(screen.getByRole("button", { name: "Add" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("The table is full.");
    await user.click(screen.getByRole("button", { name: "Move" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Not here.");
  });

  test("a failed read shows its sentence and no rows", async () => {
    open(<RowsProbe />, { "POST /api/tables/t1/query": () => json({ detail: "That query took too long" }, 422) });
    expect(await screen.findByRole("alert")).toHaveTextContent("That query took too long");
    expect(screen.getByText("total 0")).toBeInTheDocument();
  });
});
