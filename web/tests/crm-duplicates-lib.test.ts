import { describe, expect, test } from "vitest";
import type { BookTable, TableRow } from "@/lib/api";
import { choosable, comparedColumns, nameOfRow, sameValue, startPicks, takesOf } from "@/lib/crm-duplicates";
import { isEmpty } from "@/lib/tables";

const table = {
  id: "t3",
  title: "People",
  rows: 2,
  columns: [
    { id: "n", title: "Name", kind: "text", options: {} },
    { id: "e", title: "Email", kind: "email", options: {} },
    { id: "co", title: "Company", kind: "link", options: {} },
    { id: "f", title: "Files", kind: "file", options: {} },
    { id: "at", title: "Made", kind: "created_at", options: {} },
    { id: "ph", title: "Phone", kind: "phone", options: {} },
  ],
  views: [],
} as unknown as BookTable;
const row = (id: string, cells: Record<string, unknown>): TableRow => ({ id, cells });

describe("joining two rows", () => {
  test("the worked out columns are not compared, and links and files are not chosen", () => {
    expect(comparedColumns(table).map((column) => column.id)).toEqual(["n", "e", "co", "f", "ph"]);
    expect(choosable(table.columns[2])).toBe(false);
    expect(choosable(table.columns[3])).toBe(false);
    expect(choosable(table.columns[0])).toBe(true);
  });

  test("two values are the same when they are the same as JSON, and an absent one is empty", () => {
    expect(sameValue("a", "a")).toBe(true);
    expect(sameValue(null, undefined)).toBe(true);
    expect(sameValue("a", "b")).toBe(false);
  });

  test("the kept row's value is picked, unless it is empty and the dropped row's is not", () => {
    const keep = row("k", { n: "Ada", e: null, ph: "" });
    const drop = row("d", { n: "Ada L", e: "ada@example.com", ph: "+1", co: null });
    expect(startPicks(table, keep, drop, isEmpty)).toEqual({ n: "k", e: "d", ph: "d" });
  });

  test("a column the same in both needs no choice", () => {
    expect(startPicks(table, row("k", { n: "Ada" }), row("d", { n: "Ada" }), isEmpty)).toEqual({});
  });

  test("a pick becomes keep or drop for the API", () => {
    expect(takesOf({ n: "k", e: "d" }, "k")).toEqual({ n: "keep", e: "drop" });
  });

  test("a row's name is its name column, and a row with none is Untitled", () => {
    expect(nameOfRow(row("a", { n: "Ada" }), "n")).toBe("Ada");
    expect(nameOfRow(row("b", { n: null }), "n")).toBe("Untitled");
  });
});
