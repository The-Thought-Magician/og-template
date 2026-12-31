import { describe, expect, test } from "vitest";
import type { TableColumn, TableView } from "@/lib/api";
import { draftOf, EMPTY_DRAFT, freshCondition, groupOf, isGroup, isSortable, itemsOf, removeAt, replaceAt, sameDraft, shapeOf, withItems, withOp } from "@/lib/table-filter";

const col = (id: string, kind: TableColumn["kind"], options: Record<string, unknown> = {}): TableColumn => ({ id, title: id, kind, options });
const view = (options: Record<string, unknown>): TableView => ({ id: "v1", title: "Grid", kind: "grid", options, shared: null });
const cond = { column: "a", op: "is", value: "x" };

describe("the groups of a filter", () => {
  test("nothing saved is an empty group, and a bare condition is a group of one", () => {
    expect(groupOf(undefined)).toEqual({ all: [] });
    expect(groupOf(cond)).toEqual({ all: [cond] });
    expect(groupOf({ any: [cond] })).toEqual({ any: [cond] });
  });

  test("a group is told from a condition, and its items and words are read and kept", () => {
    expect(isGroup(cond)).toBe(false);
    expect(isGroup({ all: [] })).toBe(true);
    expect(isGroup({ any: [] })).toBe(true);
    expect(itemsOf({ all: [cond] })).toEqual([cond]);
    expect(itemsOf({ any: [cond] })).toEqual([cond]);
    expect(withItems({ any: [] }, [cond])).toEqual({ any: [cond] });
    expect(withItems({ all: [] }, [cond])).toEqual({ all: [cond] });
  });

  test("the draft of a view is its filter and sort, and an unsaved draft differs", () => {
    expect(draftOf(view({}))).toEqual(EMPTY_DRAFT);
    const saved = draftOf(view({ filter: { all: [cond] }, sort: [{ column: "a", dir: "desc" }] }));
    expect(saved).toEqual({ filter: { all: [cond] }, sort: [{ column: "a", dir: "desc" }] });
    expect(sameDraft(saved, saved)).toBe(true);
    expect(sameDraft(saved, EMPTY_DRAFT)).toBe(false);
  });

  test("a list is changed at one place, and the other places keep their order", () => {
    expect(replaceAt(["a", "b", "c"], 1, "x")).toEqual(["a", "x", "c"]);
    expect(removeAt(["a", "b", "c"], 0)).toEqual(["b", "c"]);
  });
});

describe("what a condition takes", () => {
  test("an operator with no value, a file or a tick box takes no input", () => {
    expect(shapeOf("text", "empty")).toBe("none");
    expect(shapeOf("text", "not_empty")).toBe("none");
    expect(shapeOf("file", "empty")).toBe("none");
    expect(shapeOf("checkbox", "is")).toBe("none");
  });

  test("a date reads a period for within and a day for the rest, and the others read a text, a number or ids", () => {
    expect(shapeOf("date", "within")).toBe("within");
    expect(shapeOf("date", "before")).toBe("day");
    expect(shapeOf("number", "<")).toBe("number");
    expect(shapeOf("text", "contains")).toBe("text");
    expect(shapeOf("choice", "any_of")).toBe("ids");
    expect(shapeOf("choices", "all_of")).toBe("ids");
  });

  test("a new value starts empty, a tick box is ticked, a period starts at today and a list starts empty", () => {
    expect(withOp(col("a", "text"), "text", "is")).toEqual({ column: "a", op: "is", value: "" });
    expect(withOp(col("a", "number"), "number", "=")).toEqual({ column: "a", op: "=", value: "" });
    expect(withOp(col("a", "date"), "date", "within")).toEqual({ column: "a", op: "within", value: "today" });
    expect(withOp(col("a", "choice"), "choice", "any_of")).toEqual({ column: "a", op: "any_of", value: [] });
    expect(withOp(col("a", "checkbox"), "checkbox", "is")).toEqual({ column: "a", op: "is", value: true });
    expect(withOp(col("a", "text"), "text", "empty")).toEqual({ column: "a", op: "empty", value: undefined });
  });

  test("a new condition uses the first operator of its family", () => {
    expect(freshCondition(col("c", "choice"), "choice")).toEqual({ column: "c", op: "any_of", value: [] });
  });

  test("a column that can be sorted is not a choice list, a link, a file or a lookup", () => {
    expect(isSortable(col("a", "text"))).toBe(true);
    expect(isSortable(col("a", "choices"))).toBe(false);
    expect(isSortable(col("a", "link"))).toBe(false);
    expect(isSortable(col("a", "file"))).toBe(false);
    expect(isSortable(col("a", "lookup"))).toBe(false);
  });
});
