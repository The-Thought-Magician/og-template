import { screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, test, vi } from "vitest";
import { GroupSections } from "@/components/tables/group-sections";
import type { Book, BookTable, TableColumn, TableRow, TableView } from "@/lib/api";
import { contextOf, dayText } from "@/lib/tables";
import { json, open } from "./server";

const choice = (id: string, name: string) => ({ id, name, colour: "blue" });
const columns: BookTable["columns"] = [
  { id: "n1", title: "Name", kind: "text", options: {} },
  { id: "s1", title: "Status", kind: "choice", options: { choices: [choice("x1", "Doing"), choice("x2", "Done")] } },
  { id: "d1", title: "Due", kind: "date", options: {} },
  { id: "a1", title: "Amount", kind: "number", options: { decimals: 0, sign: "" } },
];
const table: BookTable = { id: "t1", title: "Tasks", rows: 3, columns, views: [] };
const book: Book = { id: "b1", title: "Plan", colour: "blue", archived: false, team_id: "t", role: "member", people: [], tables: [table] };
const ctx = contextOf(book, "UTC");
const grid = (group: string): TableView => ({ id: "v1", title: "Grid", kind: "grid", options: { group }, shared: null });

const write: TableRow = { id: "r1", cells: { n1: "Write", s1: "x1", d1: null, a1: null } };
const sum = (groups: unknown[], more = 0) => json({ groups, total: 3, more });
const groups = [
  { key: "x1", split: null, values: [2], count: 2 },
  { key: null, split: null, values: [1], count: 1 },
];

function setup(group = "s1", summary: () => Response = () => sum(groups, 1), routes: Record<string, () => Response> = {}) {
  const act = vi.fn(async (change: () => Promise<unknown>) => {
    await change();
    return true;
  });
  const calls = open(
    <GroupSections book={book} table={table} view={grid(group)} ctx={ctx} filter={{ all: [] }} sort={[]} search="" version={0} act={act} open={vi.fn()} />,
    {
      "POST /api/tables/t1/summary": summary,
      "POST /api/tables/t1/query": () => json({ rows: [write], total: 1, next: null }),
      ...routes,
    },
  );
  return { calls, user: userEvent.setup() };
}

const queries = (calls: ReturnType<typeof setup>["calls"]) => calls.filter((call) => call.route === "POST /api/tables/t1/query");

describe("grouped rows", () => {
  test("each group has a heading with its name and count, closed to begin with", async () => {
    setup();
    const doing = await screen.findByRole("button", { name: "Doing (2 rows)" });
    expect(doing).toHaveAttribute("aria-expanded", "false");
    expect(screen.getByRole("button", { name: "Empty (1 row)" })).toHaveAttribute("aria-expanded", "false");
  });

  test("the summary counts the rows by the grouping column, with the page's filter and search", async () => {
    const { calls } = setup();
    await screen.findByRole("button", { name: "Doing (2 rows)" });
    const body = calls.find((call) => call.route === "POST /api/tables/t1/summary")?.body as Record<string, unknown>;
    expect(body).toMatchObject({ by: "s1", measures: [{ measure: "count" }], filter: { all: [] } });
    expect(body).not.toHaveProperty("step");
    expect(body).not.toHaveProperty("search");
  });

  test("opening a group reads its rows with the group's choice, and closing hides them", async () => {
    const { calls, user } = setup();
    const doing = await screen.findByRole("button", { name: "Doing (2 rows)" });
    await user.click(doing);
    expect(doing).toHaveAttribute("aria-expanded", "true");
    expect(await screen.findByRole("gridcell", { name: "Name: Write" })).toBeInTheDocument();
    const body = queries(calls)[0].body as { filter: { all: unknown[] } };
    expect(body.filter.all[1]).toEqual({ column: "s1", op: "any_of", value: ["x1"] });
    await user.click(doing);
    expect(doing).toHaveAttribute("aria-expanded", "false");
  });

  test("the group with no value reads the rows that are empty", async () => {
    const { calls, user } = setup();
    await user.click(await screen.findByRole("button", { name: "Empty (1 row)" }));
    await screen.findByRole("gridcell", { name: "Name: Write" });
    expect((queries(calls)[0].body as { filter: { all: unknown[] } }).filter.all[1]).toEqual({ column: "s1", op: "empty" });
  });

  test("a number group reads the rows with that number", async () => {
    const answer = () => sum([{ key: "12", split: null, values: [1], count: 1 }]);
    const { calls, user } = setup("a1", answer);
    await user.click(await screen.findByRole("button", { name: "12 (1 row)" }));
    await screen.findByRole("gridcell", { name: "Name: Write" });
    expect((queries(calls)[0].body as { filter: { all: unknown[] } }).filter.all[1]).toEqual({ column: "a1", op: "=", value: "12" });
  });

  test("a date group is counted by the day and named by it", async () => {
    const answer = () => sum([{ key: "2026-12-31", split: null, values: [1], count: 1 }]);
    const { calls } = setup("d1", answer);
    await screen.findByRole("button", { name: `${dayText("2026-12-31")} (1 row)` });
    expect((calls.find((call) => call.route === "POST /api/tables/t1/summary")?.body as Record<string, unknown>).step).toBe("day");
  });

  test("says how many groups are left out", async () => {
    setup();
    expect(await screen.findByText("1 group is left out.")).toBeInTheDocument();
  });

  test("a failed count says why", async () => {
    setup("s1", () => json({ detail: "That query took too long" }, 422));
    expect(await screen.findByRole("alert")).toHaveTextContent("That query took too long");
  });

  test("says how many groups are left out when more than one is", async () => {
    setup("s1", () => sum(groups, 2));
    expect(await screen.findByText("2 groups are left out.")).toBeInTheDocument();
  });

  test("a group whose rows cannot be read says why", async () => {
    const { user } = setup("s1", undefined, { "POST /api/tables/t1/query": () => json({ detail: "The rows are not here." }, 500) });
    await user.click(await screen.findByRole("button", { name: "Doing (2 rows)" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("The rows are not here.");
  });

  test("a change made in a group says what it did", async () => {
    const { user } = setup("s1", undefined, { "POST /api/tables/t1/rows/change": () => json([write]) });
    await user.click(await screen.findByRole("button", { name: "Doing (2 rows)" }));
    await user.click(await screen.findByRole("gridcell", { name: "Name: Write" }));
    await user.keyboard("{Delete}");
    expect(await screen.findByText("Cleared 1 row.")).toBeInTheDocument();
  });

  test("a group of linked rows keeps the rows that link to it, by the id of the row", async () => {
    const projects: TableColumn = { id: "k1", title: "Project", kind: "link", options: { table: "t2" } };
    const linked: BookTable = { ...table, columns: [...columns, projects] };
    const linkedBook: Book = { ...book, tables: [linked] };
    const calls = open(
      <GroupSections book={linkedBook} table={linked} view={grid("k1")} ctx={contextOf(linkedBook, "UTC")} filter={{ all: [] }} sort={[]} search="" version={0} act={vi.fn()} open={vi.fn()} />,
      {
        "POST /api/tables/t1/summary": () => sum([{ key: { id: "p7", name: "Site" }, split: null, values: [1], count: 1 }]),
        "POST /api/tables/t1/query": () => json({ rows: [], total: 0, next: null }),
      },
    );
    await userEvent.setup().click(await screen.findByRole("button", { name: "Site (1 row)" }));
    await vi.waitFor(() => expect(queries(calls)).toHaveLength(1));
    expect(queries(calls)[0].body).toMatchObject({ filter: { all: [{ all: [] }, { column: "k1", op: "any_of", value: ["p7"] }] } });
  });
});
