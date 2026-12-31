import { expect, test } from "vitest";
import { draftFromAddress } from "@/lib/table-filter";

test("an address opens a draft only when it reads as a filter and a sort", () => {
  expect(draftFromAddress(null)).toBeNull();
  expect(draftFromAddress("not json")).toBeNull();
  expect(draftFromAddress("{}")).toBeNull();
  expect(draftFromAddress("null")).toBeNull();
});

test("a filter that is one condition is kept as a group of one", () => {
  const condition = { column: "c1", op: "is", value: "Ana" };
  const text = JSON.stringify({ filter: condition, sort: [{ column: "c1", dir: "desc" }] });
  expect(draftFromAddress(text)).toEqual({ filter: { all: [condition] }, sort: [{ column: "c1", dir: "desc" }] });
});

test("a group is kept as it is", () => {
  const group = { any: [{ column: "c1", op: "empty" }] };
  expect(draftFromAddress(JSON.stringify({ filter: group, sort: [] }))).toEqual({ filter: group, sort: [] });
});
