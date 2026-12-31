import { screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, test } from "vitest";
import { TableBody } from "@/components/tables/table-body";
import type { Book, BookTable, TableView } from "@/lib/api";
import { draftOf } from "@/lib/table-filter";
import { json, open } from "./server";

const columns: BookTable["columns"] = [
  { id: "n1", title: "Name", kind: "text", options: {} },
  { id: "s1", title: "Status", kind: "choice", options: { choices: [{ id: "x1", name: "Doing", colour: "blue" }] } },
];
const table: BookTable = { id: "t1", title: "Tasks", rows: 1, columns, views: [] };
const grid: TableView = { id: "v1", title: "Grid", kind: "grid", options: {}, shared: null };
const book: Book = { id: "b1", title: "Plan", colour: "blue", archived: false, team_id: "t1", role: "member", people: [], tables: [table] };
const empty = () => json({ rows: [], total: 0, next: null });

function body(view: TableView, shown: BookTable = table) {
  return <TableBody book={book} table={shown} view={view} act={async () => true} version={0} draft={draftOf(view)} search="" />;
}

describe("the body of a table", () => {
  test("says why the rows could not be read", async () => {
    open(body(grid), { "POST /api/tables/t1/query": () => json({ detail: "The filter is not valid." }, 422) });
    expect(await screen.findByRole("alert")).toHaveTextContent("The filter is not valid.");
  });

  test("says that files are off when the table has a file column", async () => {
    const withFile: BookTable = { ...table, columns: [...columns, { id: "f1", title: "Scan", kind: "file", options: {} }] };
    open(body(grid, withFile), { "POST /api/tables/t1/query": empty });
    expect(await screen.findByText("Files are turned off, so file cells cannot be changed.")).toBeInTheDocument();
  });

  test("a grouped view shows its groups, and counts them on the server", async () => {
    const grouped: TableView = { ...grid, options: { group: "s1" } };
    const calls = open(body(grouped), {
      "POST /api/tables/t1/summary": () => json({ groups: [{ key: "x1", split: null, values: [1], count: 1 }], total: 1, more: 0 }),
      "POST /api/tables/t1/query": empty,
    });
    expect(await screen.findByRole("button", { name: "Doing (1 row)" })).toHaveAttribute("aria-expanded", "false");
    expect(calls.some((call) => call.route === "POST /api/tables/t1/summary")).toBe(true);
  });

  test("rows removed from the grid say how many went", async () => {
    const calls = open(body(grid), {
      "POST /api/tables/t1/query": () => json({ rows: [{ id: "r1", cells: { n1: "Ada", s1: null } }], total: 1, next: null }),
      "POST /api/tables/t1/rows/delete": () => new Response(null, { status: 204 }),
    });
    await userEvent.click(await screen.findByRole("checkbox", { name: "Select row 1" }));
    await userEvent.click(screen.getByRole("button", { name: "Remove 1 selected row" }));
    await userEvent.click(screen.getByRole("button", { name: "Remove the rows" }));
    expect(await screen.findByText("Removed 1 row.")).toHaveAttribute("role", "status");
    expect(calls.find((call) => call.route === "POST /api/tables/t1/rows/delete")?.body).toEqual({ ids: ["r1"] });
  });
});
