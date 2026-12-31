import { describe, expect, test } from "vitest";
import type { TableColumn } from "@/lib/api";
import { BLANK_VIEW, groupable, measureFits, optionsOf, type ViewSpec } from "@/lib/table-views";
import { familyOf } from "@/lib/tables";

const col = (id: string, kind: TableColumn["kind"], options: Record<string, unknown> = {}): TableColumn => ({ id, title: id, kind, options });
const columns = [col("n", "text"), col("a", "number"), col("d", "date"), col("k", "checkbox"), col("s", "choice"), col("f", "file"), col("l", "long_text"), col("u", "lookup")];
const find = (id: string) => columns.find((column) => column.id === id)!;
const family = (column: TableColumn) => familyOf(column, find);
const spec = (change: Partial<ViewSpec>): ViewSpec => ({ ...BLANK_VIEW, ...change });

describe("which columns a view can group by", () => {
  test("a long text, a file and a lookup cannot be grouped by", () => {
    expect(groupable(col("a", "text"))).toBe(true);
    expect(groupable(col("a", "long_text"))).toBe(false);
    expect(groupable(col("a", "file"))).toBe(false);
    expect(groupable(col("a", "lookup"))).toBe(false);
  });
});

describe("which columns a chart can measure", () => {
  test("a checked count needs a tick box, a sum or average a number, a least or greatest a number or date, and the others any column", () => {
    expect(measureFits("checked", "checkbox")).toBe(true);
    expect(measureFits("checked", "number")).toBe(false);
    expect(measureFits("sum", "number")).toBe(true);
    expect(measureFits("sum", "text")).toBe(false);
    expect(measureFits("average", "text")).toBe(false);
    expect(measureFits("min", "date")).toBe(true);
    expect(measureFits("max", "number")).toBe(true);
    expect(measureFits("min", "text")).toBe(false);
    expect(measureFits("filled", "text")).toBe(true);
    expect(measureFits("empty", "file")).toBe(true);
  });
});

describe("the options of a new view", () => {
  test("a grid takes no options", () => {
    expect(optionsOf(spec({ kind: "grid" }), family, find)).toEqual({});
  });

  test("a board needs its choice column", () => {
    expect(optionsOf(spec({ kind: "board" }), family, find)).toBeNull();
    expect(optionsOf(spec({ kind: "board", choice: "s" }), family, find)).toEqual({ by: "s" });
  });

  test("a calendar needs its date, and takes an end only when one is chosen", () => {
    expect(optionsOf(spec({ kind: "calendar" }), family, find)).toBeNull();
    expect(optionsOf(spec({ kind: "calendar", date: "d" }), family, find)).toEqual({ date: "d" });
    expect(optionsOf(spec({ kind: "calendar", date: "d", end: "d" }), family, find)).toEqual({ date: "d", end: "d" });
  });

  test("a gallery needs its picture column", () => {
    expect(optionsOf(spec({ kind: "gallery" }), family, find)).toBeNull();
    expect(optionsOf(spec({ kind: "gallery", cover: "f" }), family, find)).toEqual({ cover: "f" });
  });

  test("a count takes no column and a sum needs a number", () => {
    expect(optionsOf(spec({ kind: "chart", chart: "bar", measure: "count" }), family, find)).toEqual({ chart: "bar", measure: "count" });
    expect(optionsOf(spec({ kind: "chart", measure: "sum" }), family, find)).toBeNull();
    expect(optionsOf(spec({ kind: "chart", measure: "sum", column: "n" }), family, find)).toBeNull();
    expect(optionsOf(spec({ kind: "chart", measure: "sum", column: "a" }), family, find)).toEqual({ chart: "bar", measure: "sum", column: "a" });
  });

  test("a grouping or split is kept, and a date one needs a step that is then kept", () => {
    expect(optionsOf(spec({ kind: "chart", measure: "count", by: "s", split: "n" }), family, find)).toEqual({ chart: "bar", measure: "count", by: "s", split: "n" });
    expect(optionsOf(spec({ kind: "chart", measure: "count", by: "d" }), family, find)).toBeNull();
    expect(optionsOf(spec({ kind: "chart", measure: "count", by: "d", step: "month" }), family, find)).toEqual({ chart: "bar", measure: "count", by: "d", step: "month" });
    expect(optionsOf(spec({ kind: "chart", measure: "count", split: "d", step: "year" }), family, find)).toEqual({ chart: "bar", measure: "count", split: "d", step: "year" });
  });

  test("a step is not sent when no grouping or split is a date", () => {
    expect(optionsOf(spec({ kind: "chart", measure: "count", by: "s", step: "month" }), family, find)).toEqual({ chart: "bar", measure: "count", by: "s" });
  });
});
