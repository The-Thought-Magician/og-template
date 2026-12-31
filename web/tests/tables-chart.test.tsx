import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, test, vi } from "vitest";
import { ChartView } from "@/components/tables/chart-view";
import type { Book, BookTable, TableView } from "@/lib/api";
import { contextOf } from "@/lib/tables";
import { json, open } from "./server";
import { draftOf } from "@/lib/table-filter";

const choice = (id: string, name: string) => ({ id, name, colour: "blue" });
const columns: BookTable["columns"] = [
  { id: "n1", title: "Name", kind: "text", options: {} },
  { id: "a1", title: "Amount", kind: "number", options: { decimals: 0, sign: "" } },
  { id: "s1", title: "Status", kind: "choice", options: { choices: [choice("x1", "Doing"), choice("x2", "Done")] } },
  { id: "s2", title: "Team", kind: "choice", options: { choices: [choice("y1", "Red"), choice("y2", "Blue")] } },
];
const table: BookTable = { id: "t1", title: "Tasks", rows: 8, columns, views: [] };
const book: Book = { id: "b1", title: "Plan", colour: "blue", archived: false, team_id: "t", role: "member", people: [], tables: [table] };
const ctx = contextOf(book, "UTC");

const chart = (options: Record<string, unknown>): TableView => ({ id: "v1", title: "Progress", kind: "chart", options: { chart: "bar", measure: "count", ...options }, shared: null });
const group = (key: unknown, values: unknown[], split: unknown = null) => ({ key, split, values, count: 1 });
const summary = (groups: unknown[], more = 0) => json({ groups, more, total: groups.length });

afterEach(() => {
  vi.restoreAllMocks();
});

function setup(view: TableView, answer: () => Response = () => summary([group("x1", [3]), group("x2", [5])])) {
  const calls = open(<ChartView table={table} view={view} ctx={ctx} version={0} draft={draftOf(view)} search="" />, { "POST /api/tables/t1/summary": answer });
  return { calls, user: userEvent.setup() };
}

const drawn = () => screen.findByRole("img", { name: "Count by Status" });

describe("a bar chart", () => {
  test("draws a bar for each group with its value and its name under it", async () => {
    setup(chart({ by: "s1" }));
    const figure = await drawn();
    expect(within(figure).getByText("3")).toBeInTheDocument();
    expect(within(figure).getAllByText("5").length).toBeGreaterThan(0);
    expect(within(figure).getByText("Doing")).toBeInTheDocument();
    expect(within(figure).getByText("Done")).toBeInTheDocument();
    expect(within(figure).getByText("Status")).toBeInTheDocument();
  });

  test("the data is also a table under a button", async () => {
    const { user } = setup(chart({ by: "s1" }));
    await drawn();
    const button = screen.getByRole("button", { name: "Show the data as a table" });
    expect(button).toHaveAttribute("aria-expanded", "false");
    await user.click(button);
    const data = screen.getByRole("table", { name: "Progress" });
    expect(within(data).getByRole("rowheader", { name: "Doing" })).toBeInTheDocument();
    expect(within(data).getByRole("cell", { name: "5" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Hide the data" })).toHaveAttribute("aria-expanded", "true");
  });

  test("a value that cannot be drawn shows as no value", async () => {
    const { user } = setup(chart({ by: "s1", measure: "average", column: "a1" }), () => summary([group("x1", [null])]));
    await user.click(await screen.findByRole("button", { name: "Show the data as a table" }));
    expect(screen.getByRole("cell", { name: "No value" })).toBeInTheDocument();
  });

  test("says how many groups are left out", async () => {
    setup(chart({ by: "s1" }), () => summary([group("x1", [3])], 4));
    expect(await screen.findByText("4 groups are left out.")).toBeInTheDocument();
  });

  test("says how many groups are left out, in the singular for one", async () => {
    setup(chart({ by: "s1" }), () => summary([group("x1", [3])], 1));
    expect(await screen.findByText("1 group is left out.")).toBeInTheDocument();
  });

  test("a text answer is not drawn as a number", async () => {
    setup(chart({ by: "s1", measure: "min", column: "n1" }), () => summary([group("x1", ["Apple"])]));
    expect(await screen.findByRole("img", { name: "Least of Name by Status" })).toBeInTheDocument();
    expect(document.body).not.toHaveTextContent("NaN");
  });

  test("the data table of a chart with no grouping heads its first column Rows", async () => {
    const { user } = setup(chart({}), () => summary([group(null, [9])]));
    await user.click(await screen.findByRole("button", { name: "Show the data as a table" }));
    expect(screen.getByRole("columnheader", { name: "Rows" })).toBeInTheDocument();
  });

  test("the data table of a split chart heads each column with its split value, and a missing value says so", async () => {
    const { user } = setup(chart({ by: "s1", split: "s2" }), () => summary([group("x1", [3], "y1"), group("x1", [1], "y2"), group("x2", [5], "y1")]));
    await user.click(await screen.findByRole("button", { name: "Show the data as a table" }));
    expect(screen.getByRole("columnheader", { name: "Red" })).toBeInTheDocument();
    expect(screen.getByRole("columnheader", { name: "Blue" })).toBeInTheDocument();
    expect(screen.getByRole("cell", { name: "No value" })).toBeInTheDocument();
  });

  test("a chart with no rows says so", async () => {
    setup(chart({ by: "s1" }), () => summary([]));
    expect(await screen.findByText("No rows to show.")).toBeInTheDocument();
  });

  test("a chart with several split values has a legend of their names", async () => {
    setup(chart({ by: "s1", split: "s2" }), () => summary([group("x1", [3], "y1"), group("x1", [1], "y2"), group("x2", [5], "y1")]));
    await drawn();
    expect(await screen.findByText("Red")).toBeInTheDocument();
    expect(screen.getByText("Blue")).toBeInTheDocument();
  });

  test("with no grouping, the chart is one bar named for all rows", async () => {
    setup(chart({}), () => summary([group(null, [9])]));
    expect(await screen.findByRole("img", { name: "Count by all rows" })).toBeInTheDocument();
  });

  test("a failed read says why", async () => {
    setup(chart({ by: "s1" }), () => json({ detail: "That query took too long" }, 422));
    expect(await screen.findByRole("alert")).toHaveTextContent("That query took too long");
  });

  test("a read of the chart sends the grouping, the measure and the step of a date", async () => {
    const { calls } = setup(chart({ by: "s1", measure: "sum", column: "a1", step: "month" }));
    await screen.findByRole("img", { name: "Sum of Amount by Status" });
    const body = calls.find((call) => call.route === "POST /api/tables/t1/summary")?.body as Record<string, unknown>;
    expect(body).toMatchObject({ by: "s1", step: "month", measures: [{ measure: "sum", column: "a1" }] });
  });
});

describe("a line chart", () => {
  test("draws one line for each split value and writes each point's value", async () => {
    setup(chart({ chart: "line", by: "s1", split: "s2" }), () => summary([group("x1", [3], "y1"), group("x2", [5], "y1"), group("x1", [1], "y2")]));
    expect(await screen.findByText("Blue")).toBeInTheDocument();
    expect(document.querySelectorAll("polyline")).toHaveLength(2);
    expect(screen.getByText("3")).toBeInTheDocument();
  });
});

describe("a pie chart", () => {
  test("draws a slice for each group with its share in words", async () => {
    setup(chart({ chart: "pie", by: "s1" }));
    expect(await screen.findByText("Doing: 3 (37.5%)")).toBeInTheDocument();
    expect(screen.getByText("Done: 5 (62.5%)")).toBeInTheDocument();
  });

  test("past twelve slices, the smallest groups are added up into Others", async () => {
    const many = Array.from({ length: 13 }, (_, index) => group(`k${index + 1}`, [13 - index]));
    setup(chart({ chart: "pie", by: "s1" }), () => summary(many));
    expect(await screen.findByText("2 groups are in Others.")).toBeInTheDocument();
    expect(screen.getByText("Others: 3 (3.3%)")).toBeInTheDocument();
  });

  test("a pie with no grouping is one slice named for all rows", async () => {
    setup(chart({ chart: "pie" }), () => summary([group(null, [9])]));
    expect(await screen.findByRole("img", { name: "Count by all rows" })).toBeInTheDocument();
  });

  test("a pie of one group is a whole circle", async () => {
    setup(chart({ chart: "pie", by: "s1" }), () => summary([group("x1", [4])]));
    expect(await screen.findByText("Doing: 4 (100%)")).toBeInTheDocument();
    expect((await drawn()).querySelector("circle")).not.toBeNull();
  });

  test("with no positive values there is nothing to draw", async () => {
    setup(chart({ chart: "pie", by: "s1" }), () => summary([group("x1", [0])]));
    expect(await screen.findByText("No values to draw.")).toBeInTheDocument();
  });

  test("with a split, it says that only the first split value is drawn", async () => {
    setup(chart({ chart: "pie", by: "s1", split: "s2" }), () => summary([group("x1", [3], "y1"), group("x1", [1], "y2")]));
    expect(await screen.findByText("A pie draws the first split value only. The table has them all.")).toBeInTheDocument();
  });
});

describe("a number", () => {
  test("shows the one value large", async () => {
    setup(chart({ chart: "number", measure: "sum", column: "a1" }), () => summary([group(null, ["42"])]));
    expect(await screen.findByText("42")).toBeInTheDocument();
  });

  test("with no group in the answer, says there is no value", async () => {
    setup(chart({ chart: "number", measure: "sum", column: "a1" }), () => summary([]));
    expect(await screen.findByText("No value")).toBeInTheDocument();
  });
});
