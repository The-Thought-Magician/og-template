import { describe, expect, test } from "vitest";
import type { Book, BookTable, TableColumn, TableView } from "@/lib/api";
import {
  cellText,
  choiceName,
  columnsById,
  contextOf,
  copyText,
  counted,
  dayText,
  DEFAULT_WIDTH,
  familyOf,
  fromTsv,
  fromZoned,
  isEmpty,
  isWorkedOut,
  KIND_NAMES,
  momentText,
  numberText,
  OPERATORS,
  orderedColumns,
  parseText,
  rowHeightOf,
  shownColumns,
  toTsv,
  widthOf,
  zonedInput,
} from "@/lib/tables";

const column = (id: string, kind: TableColumn["kind"], options: Record<string, unknown> = {}, title = id): TableColumn => ({ id, title, kind, options });
const view = (options: Record<string, unknown> = {}): TableView => ({ id: "v1", title: "Grid", kind: "grid", options, shared: null });
const people = [
  { user_id: "u1", name: "Ada", email: "ada@example.com", role: "owner" as const },
  { user_id: "u2", name: null, email: "nameless@example.com", role: "member" as const },
];
const choice = column("c1", "choice", { choices: [{ id: "x1", name: "Doing", colour: "blue" }] });
const other = column("o1", "text", {}, "Other");
const table: BookTable = { id: "t1", title: "Tasks", rows: 0, columns: [column("n1", "text", {}, "Name"), choice, other], views: [] };
const book: Book = {
  id: "b1",
  title: "Plan",
  colour: "blue",
  archived: false,
  team_id: "t",
  role: "member",
  people,
  tables: [table, { id: "t2", title: "Other", rows: 0, columns: [column("z1", "number", { decimals: 2, sign: "$" }, "Price")], views: [] }],
};
const ctx = contextOf(book, "UTC");
const find = columnsById(book);

describe("names and families", () => {
  test("names every kind", () => {
    expect(KIND_NAMES.url).toBe("URL");
    expect(isWorkedOut("formula")).toBe(true);
    expect(isWorkedOut("text")).toBe(false);
  });

  test("gives each family of a column as the server reads it", () => {
    expect(familyOf(column("a", "number"), find)).toBe("number");
    expect(familyOf(column("a", "rating"), find)).toBe("number");
    expect(familyOf(column("a", "checkbox"), find)).toBe("checkbox");
    expect(familyOf(column("a", "date", { time: true }), find)).toBe("date");
    expect(familyOf(column("a", "created_at"), find)).toBe("date");
    expect(familyOf(column("a", "updated_at"), find)).toBe("date");
    expect(familyOf(column("a", "person"), find)).toBe("choice");
    expect(familyOf(column("a", "created_by"), find)).toBe("choice");
    expect(familyOf(column("a", "choices"), find)).toBe("choices");
    expect(familyOf(column("a", "link"), find)).toBe("choices");
    expect(familyOf(column("a", "file"), find)).toBe("file");
    expect(familyOf(column("a", "lookup"), find)).toBe("text");
    expect(familyOf(column("a", "long_text"), find)).toBe("text");
    expect(familyOf(column("a", "formula", { result: "text" }), find)).toBe("text");
    expect(familyOf(column("a", "formula", { result: "number" }), find)).toBe("number");
    expect(familyOf(column("a", "formula", { result: "checkbox" }), find)).toBe("checkbox");
    expect(familyOf(column("a", "formula", { result: "moment" }), find)).toBe("date");
    expect(familyOf(column("a", "rollup", { count: "sum" }), find)).toBe("number");
  });

  test("gives a least or greatest rollup the family of the column it reads", () => {
    const rollup = column("r", "rollup", { count: "max", column: "z1" });
    expect(familyOf(rollup, find)).toBe("number");
  });

  test("gives the operators of each family with their words", () => {
    expect(OPERATORS.text.map((item) => item.op)).toContain("not_contains");
    expect(OPERATORS.number.find((item) => item.op === "<=")?.words).toBe("is at most");
    expect(OPERATORS.date.find((item) => item.op === "within")?.words).toBe("is within");
    expect(OPERATORS.checkbox).toEqual([{ op: "is", words: "is ticked" }]);
    expect(OPERATORS.choice.map((item) => item.op)).toEqual(["any_of", "none_of", "empty", "not_empty"]);
    expect(OPERATORS.choices.map((item) => item.op)).toContain("all_of");
    expect(OPERATORS.file.map((item) => item.words)).toEqual(["has no files", "has a file"]);
  });
});

describe("columns of a view", () => {
  test("keeps the table order unless the view has an order", () => {
    expect(orderedColumns(table, view()).map((item) => item.id)).toEqual(["n1", "c1", "o1"]);
    expect(orderedColumns(table, view({ order: ["o1", "n1"] })).map((item) => item.id)).toEqual(["o1", "n1", "c1"]);
  });

  test("leaves out hidden columns, but never the name column", () => {
    expect(shownColumns(table, view({ hidden: ["c1", "n1"] })).map((item) => item.id)).toEqual(["n1", "o1"]);
  });

  test("gives a width or the default, and the height of a row", () => {
    expect(widthOf(view({ widths: { n1: 300 } }), "n1")).toBe(300);
    expect(widthOf(view(), "n1")).toBe(DEFAULT_WIDTH);
    expect(rowHeightOf(view({ height: "short" }))).toBe(32);
    expect(rowHeightOf(view({ height: "tall" }))).toBe(96);
    expect(rowHeightOf(view())).toBe(36);
  });
});

describe("cells as text", () => {
  test("shows numbers with their decimals and sign", () => {
    expect(numberText("12.5", { decimals: 2, sign: "$" })).toBe("$12.50");
    expect(numberText("12", { decimals: 1, sign: "%" })).toBe("12.0%");
    expect(numberText("3", {})).toBe("3");
    expect(numberText("3", { decimals: 0, sign: "€" })).toBe("€3");
  });

  test("counts with the noun that goes with the number", () => {
    expect(counted(0, "row", "rows")).toBe("0 rows");
    expect(counted(1, "row", "rows")).toBe("1 row");
    expect(counted(2, "row", "rows")).toBe("2 rows");
  });

  test("shows days and moments", () => {
    expect(dayText("2026-12-31")).toContain("2026");
    expect(momentText("2026-12-31T10:00:00Z", "UTC")).toContain("2026");
  });

  test("shows each kind of value", () => {
    expect(cellText(column("n", "number", { decimals: 1 }), "2", ctx)).toBe("2.0");
    expect(cellText(column("d", "date", {}), "2026-12-31", ctx)).toContain("2026");
    expect(cellText(column("d", "date", { time: true }), "2026-12-31T10:00:00Z", ctx)).toContain("2026");
    expect(cellText(column("c", "checkbox"), true, ctx)).toBe("Yes");
    expect(cellText(column("c", "choice", { choices: [{ id: "x1", name: "Doing", colour: "blue" }] }), "x1", ctx)).toBe("Doing");
    expect(cellText(choice, "gone", ctx)).toBe("Removed choice");
    expect(cellText(column("p", "person"), "u1", ctx)).toBe("Ada");
    expect(cellText(column("p", "person"), "u2", ctx)).toBe("Team member");
    expect(cellText(column("p", "person"), "u9", ctx)).toBe("Former member");
    expect(cellText(column("f", "file"), [{ id: "f", name: "a.pdf" }], ctx)).toBe("a.pdf");
    expect(cellText(column("l", "link"), { rows: [{ id: "r", name: "Home" }], total: 1 }, ctx)).toBe("Home");
    expect(cellText(column("k", "lookup"), { values: ["1", "2"], total: 2 }, ctx)).toBe("1, 2");
    expect(cellText(column("u", "text"), null, ctx)).toBe("");
    expect(cellText(column("t", "rating"), 4, ctx)).toBe("4");
  });

  test("shows the public cells of a shared view: a name, a count of files and the names of a link", () => {
    const shared = { ...ctx, shared: true };
    expect(cellText(column("p", "person"), "Ada Lovelace", shared)).toBe("Ada Lovelace");
    expect(cellText(column("p", "person"), "Team member", shared)).toBe("Team member");
    expect(cellText(column("b", "created_by"), "Ben", shared)).toBe("Ben");
    expect(cellText(column("f", "file"), 1, shared)).toBe("1 file");
    expect(cellText(column("f", "file"), 2, shared)).toBe("2 files");
    expect(cellText(column("l", "link"), { names: ["Home", "Work"], total: 2 }, shared)).toBe("Home, Work");
    expect(isEmpty({ names: [], total: 0 })).toBe(true);
  });

  test("shows the times that are worked out", () => {
    expect(cellText(column("c", "created_at"), "2026-12-31T10:00:00Z", ctx)).toContain("2026");
    expect(cellText(column("u", "updated_at"), "2026-12-31T10:00:00Z", ctx)).toContain("2026");
    expect(cellText(column("b", "created_by"), "u1", ctx)).toBe("Ada");
  });

  test("shows a formula or rollup as its family says", () => {
    expect(cellText(column("f", "formula", { result: "checkbox" }), false, ctx)).toBe("No");
    expect(cellText(column("f", "formula", { result: "checkbox" }), true, ctx)).toBe("Yes");
    expect(cellText(column("f", "formula", { result: "date" }), "2026-12-31", ctx)).toContain("2026");
    expect(cellText(column("f", "formula", { result: "moment" }), "2026-12-31T10:00:00Z", ctx)).toContain("2026");
    expect(cellText(column("f", "formula", { result: "text" }), "2026-12-31", ctx)).toBe("2026-12-31");
    expect(cellText(column("r", "rollup", { count: "sum" }), "12.5", ctx)).toBe("12.5");
    expect(cellText(column("r", "rollup", { count: "max", column: "z1" }), "2026-12-31", ctx)).toContain("2026");
  });

  test("names the choice that a value stands for", () => {
    expect(choiceName(choice, "x1")).toBe("Doing");
    expect(choiceName(choice, "nope")).toBe("Removed choice");
  });

  test("tells whether a cell is empty", () => {
    expect(isEmpty(null)).toBe(true);
    expect(isEmpty(undefined)).toBe(true);
    expect(isEmpty("")).toBe(true);
    expect(isEmpty(false)).toBe(true);
    expect(isEmpty([])).toBe(true);
    expect(isEmpty(["x"])).toBe(false);
    expect(isEmpty({ rows: [], total: 0 })).toBe(true);
    expect(isEmpty({ rows: [{ id: "r" }], total: 1 })).toBe(false);
    expect(isEmpty("text")).toBe(false);
    expect(isEmpty(0)).toBe(false);
  });

  test("copies numbers and days as they are typed, and moments in the zone", () => {
    expect(copyText(column("n", "number"), "12.5", ctx)).toBe("12.5");
    expect(copyText(column("d", "date"), "2026-12-31", ctx)).toBe("2026-12-31");
    expect(copyText(column("d", "date", { time: true }), "2026-12-31T10:00:00Z", ctx)).toBe("2026-12-31 10:00");
    expect(copyText(column("d", "date"), null, ctx)).toBe("");
    expect(copyText(column("t", "text"), "Hello", ctx)).toBe("Hello");
  });
});

describe("text as cells", () => {
  const parse = (kind: TableColumn["kind"], text: string, options: Record<string, unknown> = {}) => parseText(column("x", kind, options), text, ctx);

  test("reads a blank text as an empty cell", () => {
    expect(parse("text", "  ")).toEqual({ value: null });
  });

  test("reads text and links as they are", () => {
    expect(parse("text", " Hello ")).toEqual({ value: "Hello" });
    expect(parse("url", "https://example.com")).toEqual({ value: "https://example.com" });
  });

  test("reads numbers, with signs and commas taken away", () => {
    expect(parse("number", "1,234.5")).toEqual({ value: "1234.5" });
    expect(parse("number", "$12")).toEqual({ value: "12" });
    expect(parse("number", "50%")).toEqual({ value: "50" });
    expect(parse("number", "twelve")).toEqual({ error: "Use a number like 12.5." });
  });

  test("reads yes and no for a checkbox", () => {
    expect(parse("checkbox", "Yes")).toEqual({ value: true });
    expect(parse("checkbox", "no")).toEqual({ value: null });
    expect(parse("checkbox", "maybe")).toEqual({ error: "Use yes or no." });
  });

  test("reads a day, or a day and time in the zone", () => {
    expect(parse("date", "2026-12-31")).toEqual({ value: "2026-12-31" });
    expect(parse("date", "2026-13-40")).toEqual({ error: "Use a date like 2026-12-31." });
    expect(parse("date", "2026-12-31 10:30", { time: true })).toEqual({ value: "2026-12-31T10:30:00.000Z" });
    expect(parse("date", "tomorrow", { time: true })).toEqual({ error: "Use a date and time like 2026-12-31 10:30." });
  });

  test("reads a rating from 1 to 5", () => {
    expect(parse("rating", "4")).toEqual({ value: 4 });
    expect(parse("rating", "9")).toEqual({ error: "Use a rating from 1 to 5." });
  });

  test("reads a choice or choices by their names", () => {
    const choices = { choices: [{ id: "x1", name: "Doing", colour: "blue" }] };
    expect(parse("choice", "doing", choices)).toEqual({ value: "x1" });
    expect(parse("choice", "Later", choices)).toEqual({ error: "No choice called Later." });
    expect(parse("choices", "Doing, Doing", choices)).toEqual({ value: ["x1", "x1"] });
    expect(parse("choices", "Doing, Later", choices)).toEqual({ error: "No choice called Later." });
  });

  test("refuses a pasted choice in a column that has no choices yet", () => {
    expect(parse("choice", "Doing")).toEqual({ error: "No choice called Doing." });
    expect(parse("choices", "Doing")).toEqual({ error: "No choice called Doing." });
  });

  test("reads a team member by name", () => {
    expect(parse("person", "ada")).toEqual({ value: "u1" });
    expect(parse("person", "Bob")).toEqual({ error: "No team member called Bob." });
  });

  test("refuses a paste into a worked out column, a file or a link", () => {
    expect(parse("file", "a")).toEqual({ error: "This column cannot be pasted into." });
    expect(parse("formula", "a")).toEqual({ error: "This column cannot be pasted into." });
  });

  test("reads the moments of the zone back to an ISO time", () => {
    expect(fromZoned("2026-07-01T10:00", "Europe/London")).toBe("2026-07-01T09:00:00.000Z");
    expect(zonedInput("2026-07-01T09:00:00.000Z", "Europe/London")).toBe("2026-07-01T10:00");
  });

  test("writes and reads tab-separated text", () => {
    expect(toTsv([["a", "b"], ["c", "d"]])).toBe("a\tb\nc\td");
    expect(fromTsv("a\tb\r\nc\td\n")).toEqual([["a", "b"], ["c", "d"]]);
  });
});
