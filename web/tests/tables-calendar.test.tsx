import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, test, vi } from "vitest";
import { CalendarView } from "@/components/tables/calendar-view";
import type { Book, BookTable, TableRow, TableView } from "@/lib/api";
import { contextOf } from "@/lib/tables";
import { json, open } from "./server";
import { draftOf } from "@/lib/table-filter";

const columns: BookTable["columns"] = [
  { id: "n1", title: "Name", kind: "text", options: {} },
  { id: "d1", title: "Starts", kind: "date", options: {} },
  { id: "e1", title: "Ends", kind: "date", options: {} },
];
const table: BookTable = { id: "t1", title: "Plans", rows: 3, columns, views: [] };
const book: Book = { id: "b1", title: "Plan", colour: "blue", archived: false, team_id: "t", role: "member", people: [], tables: [table] };
const ctx = contextOf(book, "UTC");
const plain: TableView = { id: "v1", title: "Calendar", kind: "calendar", options: { date: "d1" }, shared: null };
const spanning: TableView = { id: "v2", title: "Calendar", kind: "calendar", options: { date: "d1", end: "e1" }, shared: null };

const rows: TableRow[] = [
  { id: "r1", cells: { n1: "Launch", d1: "2026-12-10", e1: null } },
  { id: "r2", cells: { n1: "Trip", d1: "2026-11-28", e1: "2026-12-02" } },
  { id: "r3", cells: { n1: "Fair", d1: "2026-12-20", e1: "2026-12-22" } },
];

beforeEach(() => {
  vi.useFakeTimers({ toFake: ["Date"] });
  vi.setSystemTime(new Date("2026-12-15T12:00:00Z"));
});

afterEach(() => {
  vi.useRealTimers();
  vi.restoreAllMocks();
});

function setup(view: TableView = spanning, answers: (() => Response)[] = [() => json({ rows, total: rows.length, next: null })]) {
  const opened = vi.fn();
  const calls = open(<CalendarView table={table} view={view} ctx={ctx} version={0} open={opened} draft={draftOf(view)} search="" />, { "POST /api/tables/t1/query": answers });
  return { calls, opened, user: userEvent.setup() };
}

// The page draws nothing until the session has loaded, so the month is waited for.
const month = () => screen.findByRole("table", { name: "December 2026" });
const queries = (calls: ReturnType<typeof setup>["calls"]) => calls.filter((call) => call.route === "POST /api/tables/t1/query");

describe("the calendar", () => {
  test("shows the month's rows on their start day and on their end day", async () => {
    setup();
    expect(await within(await month()).findByRole("button", { name: "Launch" })).toBeInTheDocument();
    expect(within(await month()).getByRole("button", { name: "Trip" })).toBeInTheDocument();
    expect(within(await month()).getAllByRole("button", { name: "Fair" })).toHaveLength(2);
    expect(within(await month()).getAllByText("Ends")).toHaveLength(2);
    expect(within(await month()).getAllByText("Starts")).toHaveLength(2);
  });

  test("reads only the shown month, by the start or the end column", async () => {
    const { calls } = setup();
    await within(await month()).findByRole("button", { name: "Launch" });
    const body = queries(calls)[0].body as { filter: { all: unknown[] } };
    expect(body.filter.all[1]).toEqual({
      any: [
        { all: [{ column: "d1", op: "on_or_after", value: "2026-12-01" }, { column: "d1", op: "on_or_before", value: "2026-12-31" }] },
        { all: [{ column: "e1", op: "on_or_after", value: "2026-12-01" }, { column: "e1", op: "on_or_before", value: "2026-12-31" }] },
      ],
    });
  });

  test("without an end column, reads the start column only", async () => {
    const { calls } = setup(plain);
    await within(await month()).findByRole("button", { name: "Launch" });
    const body = queries(calls)[0].body as { filter: { all: unknown[] } };
    expect(body.filter.all[1]).toEqual({ all: [{ column: "d1", op: "on_or_after", value: "2026-12-01" }, { column: "d1", op: "on_or_before", value: "2026-12-31" }] });
  });

  test("Next and Previous change the month and read it, and Today returns", async () => {
    const { calls, user } = setup(plain);
    await within(await month()).findByRole("button", { name: "Launch" });
    await user.click(screen.getByRole("button", { name: "Next" }));
    expect(await screen.findByRole("heading", { level: 2, name: "January 2027" })).toBeInTheDocument();
    await waitFor(() => expect(queries(calls)).toHaveLength(2));
    expect((queries(calls)[1].body as { filter: { all: unknown[] } }).filter.all[1]).toEqual({ all: [{ column: "d1", op: "on_or_after", value: "2027-01-01" }, { column: "d1", op: "on_or_before", value: "2027-01-31" }] });
    await user.click(screen.getByRole("button", { name: "Previous" }));
    await user.click(screen.getByRole("button", { name: "Previous" }));
    expect(await screen.findByRole("heading", { level: 2, name: "November 2026" })).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Today" }));
    expect(await screen.findByRole("heading", { level: 2, name: "December 2026" })).toBeInTheDocument();
  });

  test("a row opens from its name", async () => {
    const { opened, user } = setup();
    await user.click(await within(await month()).findByRole("button", { name: "Launch" }));
    expect(opened).toHaveBeenCalledWith("r1", ["r1", "r2", "r3"]);
  });

  test("a row opens from the list of days on a phone", async () => {
    const { opened, user } = setup(plain);
    await user.click(await within(await screen.findByRole("list", { name: "Days with rows" })).findByRole("button", { name: "Launch" }));
    expect(opened).toHaveBeenCalledWith("r1", ["r1", "r2", "r3"]);
  });

  test("a row with no name is shown as Untitled row", async () => {
    setup(plain, [() => json({ rows: [{ id: "r5", cells: { n1: null, d1: "2026-12-16", e1: null } }], total: 1, next: null })]);
    expect(await within(await month()).findByRole("button", { name: "Untitled row" })).toBeInTheDocument();
  });

  test("a month with no rows says so on a phone", async () => {
    setup(spanning, [() => json({ rows: [], total: 0, next: null })]);
    expect(await screen.findByText("No rows this month.")).toBeInTheDocument();
  });

  test("More reads the next page when the month has more rows", async () => {
    // Trip starts in November and has no end column here, so the second page is a December row.
    const more = [() => json({ rows: [rows[0]], total: 2, next: { sort: [], position: 1, id: "r1" } }), () => json({ rows: [rows[2]], total: 2, next: null })];
    const { calls, user } = setup(plain, more);
    await user.click(await screen.findByRole("button", { name: "More" }));
    expect(await within(await month()).findByRole("button", { name: "Fair" })).toBeInTheDocument();
    expect((queries(calls)[1].body as { after: unknown }).after).toEqual({ sort: [], position: 1, id: "r1" });
  });

  test("a failed read says why", async () => {
    setup(plain, [() => json({ detail: "That query took too long" }, 422)]);
    expect(await screen.findByRole("alert")).toHaveTextContent("That query took too long");
  });
});
