import { screen } from "@testing-library/react";
import { afterEach, describe, expect, test } from "vitest";
import { ViewBody } from "@/components/tables/view-body";
import type { Book, BookTable, TableView } from "@/lib/api";
import { url } from "./navigation";
import { config, json, open } from "./server";
import { draftOf } from "@/lib/table-filter";

const columns: BookTable["columns"] = [
  { id: "n1", title: "Name", kind: "text", options: {} },
  { id: "d1", title: "Due", kind: "date", options: {} },
  { id: "s1", title: "Status", kind: "choice", options: { choices: [{ id: "x1", name: "Doing", colour: "blue" }] } },
];
const table: BookTable = { id: "t1", title: "Tasks", rows: 1, columns, views: [] };
const book: Book = { id: "b1", title: "Plan", colour: "blue", archived: false, team_id: "t", role: "member", people: [], tables: [table] };
const row = { id: "r1", cells: { n1: "Launch", d1: null, s1: "x1" }, comments: 0 };

afterEach(() => {
  url.search = "";
});

function setup(view: TableView) {
  return open(<ViewBody book={book} table={table} view={view} act={async () => true} version={0} draft={draftOf(view)} search="" />, {
    "GET /api/config": () => json({ ...config, tables: true }),
    "POST /api/tables/t1/query": () => json({ rows: [row], total: 1, next: null }),
    "POST /api/tables/t1/summary": () => json({ groups: [], more: 0, total: 0 }),
    "GET /api/rows/r1": () => json(row),
    "GET /api/rows/r1/comments": () => json([]),
    "GET /api/rows/r1/history": () => json([]),
  });
}

describe("the view that is not a grid", () => {
  test("a board is drawn as the board", async () => {
    setup({ id: "v1", title: "Board", kind: "board", options: { by: "s1" }, shared: null });
    expect(await screen.findByRole("region", { name: "Board" })).toBeInTheDocument();
  });

  test("a calendar is drawn as the calendar", async () => {
    setup({ id: "v2", title: "Calendar", kind: "calendar", options: { date: "d1" }, shared: null });
    expect(await screen.findByRole("region", { name: "Calendar" })).toBeInTheDocument();
  });

  test("a gallery is drawn as the gallery", async () => {
    setup({ id: "v3", title: "Gallery", kind: "gallery", options: { cover: "d1" }, shared: null });
    expect(await screen.findByRole("region", { name: "Gallery" })).toBeInTheDocument();
  });

  test("a chart is drawn as the chart", async () => {
    setup({ id: "v4", title: "Chart", kind: "chart", options: { chart: "number", measure: "count" }, shared: null });
    expect(await screen.findByRole("region", { name: "Chart" })).toBeInTheDocument();
  });

  test("a row in the address opens over the view", async () => {
    url.search = "row=r1";
    setup({ id: "v1", title: "Board", kind: "board", options: { by: "s1" }, shared: null });
    expect(await screen.findByRole("heading", { name: "Launch" })).toBeInTheDocument();
  });
});
