import { describe, expect, test } from "vitest";
import { type Clash, clashesOf, forget, type Ours } from "@/lib/table-clash";
import type { TableColumn, TableRow } from "@/lib/api";

const name: TableColumn = { id: "c1", title: "Name", kind: "text", options: {} };
const amount: TableColumn = { id: "c2", title: "Amount", kind: "number", options: {} };
const columns = [name, amount];
const rows: TableRow[] = [
  { id: "r1", cells: { c1: "theirs", c2: 3 } },
  { id: "r2", cells: { c1: "same" } },
];

describe("clashesOf", () => {
  test("nothing is found while nothing of ours is saved", () => {
    expect(clashesOf(rows, new Map(), columns)).toEqual([]);
  });

  test("a cell that holds what we saved is no clash, and a row without ours is skipped", () => {
    const ours: Ours = new Map([["r2", { c1: "same" }]]);
    expect(clashesOf(rows, ours, columns)).toEqual([]);
  });

  test("a cell that another value replaced is a clash, with both values", () => {
    const ours: Ours = new Map([["r1", { c1: "mine", c2: 3 }]]);
    expect(clashesOf(rows, ours, columns)).toEqual([{ row: "r1", column: name, mine: "mine", theirs: "theirs" }]);
  });

  test("an empty cell and a cleared cell are the same, so no clash", () => {
    const ours: Ours = new Map([["r1", { c1: null, c9: null }]]);
    expect(clashesOf([{ id: "r1", cells: {} }], ours, columns)).toEqual([]);
  });

  test("a cell that was cleared by someone else is a clash, with theirs empty", () => {
    const ours: Ours = new Map([["r1", { c1: "mine" }]]);
    expect(clashesOf([{ id: "r1", cells: {} }], ours, columns)).toEqual([{ row: "r1", column: name, mine: "mine", theirs: null }]);
  });

  test("a column that is no longer in the table is not shown", () => {
    const ours: Ours = new Map([["r1", { gone: "mine" }]]);
    expect(clashesOf(rows, ours, columns)).toEqual([]);
  });
});

describe("forget", () => {
  test("the cell goes and the others of its row stay", () => {
    const clash: Clash = { row: "r1", column: name, mine: "mine", theirs: "theirs" };
    const ours: Ours = new Map([["r1", { c1: "mine", c2: 3 }]]);
    expect(forget(ours, clash).get("r1")).toEqual({ c2: 3 });
    expect(ours.get("r1")).toEqual({ c1: "mine", c2: 3 });
  });

  test("a row with no other cell stays as an empty record", () => {
    const clash: Clash = { row: "r9", column: name, mine: "mine", theirs: null };
    expect(forget(new Map([["r9", { c1: "mine" }]]), clash).get("r9")).toEqual({});
  });
});
