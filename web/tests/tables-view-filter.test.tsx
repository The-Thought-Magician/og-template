import { screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, test, vi } from "vitest";
import BookPage from "@/app/tables/[id]/page";
import type { Book, BookTable, TableView } from "@/lib/api";
import { url } from "./navigation";
import { Boundary, config, json, open } from "./server";

const on = { "GET /api/config": () => json({ ...config, tables: true }) };
const choiceColumn = { id: "c2", title: "Status", kind: "choice" as const, options: { choices: [{ id: "s1", name: "To do", colour: "blue" }] } };
const tasks: BookTable = {
  id: "t1",
  title: "Tasks",
  rows: 1,
  columns: [
    { id: "c1", title: "Name", kind: "text", options: {} },
    choiceColumn,
    { id: "c3", title: "Due", kind: "date", options: {} },
    { id: "c4", title: "Photo", kind: "file", options: {} },
  ],
  views: [],
};
const book = (view: TableView): Book => ({
  id: "i1",
  title: "Plan",
  colour: "blue",
  archived: false,
  team_id: "t1",
  role: "member",
  people: [],
  tables: [{ ...tasks, views: [view] }],
});
const rows = () => json({ rows: [{ id: "r1", cells: { c1: "Ann", c2: "s1", c3: null, c4: null } }], total: 1, next: null });
const summary = () => json({ groups: [], more: 0, total: 0 });
const lastBody = (calls: { route: string; body: unknown }[], route: string) => calls.filter((call) => call.route === route).at(-1)?.body;

beforeEach(() => {
  vi.clearAllMocks();
});

afterEach(() => {
  url.search = "";
});

describe("the filter bar over the views that are not a grid", () => {
  test("a board reads its lanes with the search on the page", async () => {
    const view: TableView = { id: "v2", title: "Board", kind: "board", options: { by: "c2" }, shared: null };
    url.search = "?table=t1&view=v2";
    const calls = open(
      <Boundary>
        <BookPage />
      </Boundary>,
      { ...on, "GET /api/books/i1": () => json(book(view)), "POST /api/tables/t1/query": rows },
    );
    await userEvent.type(await screen.findByRole("searchbox", { name: "Search this table" }), "ann");
    await vi.waitFor(() => expect(lastBody(calls, "POST /api/tables/t1/query")).toMatchObject({ search: "ann" }));
  });

  test("a calendar reads the month with the search on the page", async () => {
    const view: TableView = { id: "v2", title: "Calendar", kind: "calendar", options: { date: "c3" }, shared: null };
    url.search = "?table=t1&view=v2";
    const calls = open(
      <Boundary>
        <BookPage />
      </Boundary>,
      { ...on, "GET /api/books/i1": () => json(book(view)), "POST /api/tables/t1/query": rows },
    );
    await userEvent.type(await screen.findByRole("searchbox", { name: "Search this table" }), "ann");
    await vi.waitFor(() => expect(lastBody(calls, "POST /api/tables/t1/query")).toMatchObject({ search: "ann" }));
  });

  test("a gallery reads its cards with the search on the page", async () => {
    const view: TableView = { id: "v2", title: "Gallery", kind: "gallery", options: { cover: "c4" }, shared: null };
    url.search = "?table=t1&view=v2";
    const calls = open(
      <Boundary>
        <BookPage />
      </Boundary>,
      { ...on, "GET /api/books/i1": () => json(book(view)), "POST /api/tables/t1/query": rows },
    );
    await userEvent.type(await screen.findByRole("searchbox", { name: "Search this table" }), "ann");
    await vi.waitFor(() => expect(lastBody(calls, "POST /api/tables/t1/query")).toMatchObject({ search: "ann" }));
  });

  test("a chart counts with the search on the page", async () => {
    const view: TableView = { id: "v2", title: "Chart", kind: "chart", options: { chart: "bar", measure: "count" }, shared: null };
    url.search = "?table=t1&view=v2";
    const calls = open(
      <Boundary>
        <BookPage />
      </Boundary>,
      { ...on, "GET /api/books/i1": () => json(book(view)), "POST /api/tables/t1/summary": summary },
    );
    await userEvent.type(await screen.findByRole("searchbox", { name: "Search this table" }), "ann");
    await vi.waitFor(() => expect(lastBody(calls, "POST /api/tables/t1/summary")).toMatchObject({ search: "ann" }));
  });

  test("the filter of the view is what a chart counts before anything is changed", async () => {
    const view: TableView = { id: "v2", title: "Chart", kind: "chart", options: { chart: "bar", measure: "count", filter: { all: [{ column: "c2", op: "is", value: "s1" }] } }, shared: null };
    url.search = "?table=t1&view=v2";
    const calls = open(
      <Boundary>
        <BookPage />
      </Boundary>,
      { ...on, "GET /api/books/i1": () => json(book(view)), "POST /api/tables/t1/summary": summary },
    );
    await screen.findByRole("searchbox", { name: "Search this table" });
    await vi.waitFor(() => expect(lastBody(calls, "POST /api/tables/t1/summary")).toMatchObject({ filter: { all: [{ column: "c2", op: "is", value: "s1" }] } }));
  });
});
