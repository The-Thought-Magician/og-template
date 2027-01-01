import { describe, expect, test } from "vitest";
import type { CrmStage, TableRow } from "@/lib/api";
import { dealCount, dealsIn, stageOf, valueText } from "@/lib/crm-pipeline";

const stages: CrmStage[] = [
  { id: "s1", stage: "New", count: 0, total: "0", expected: "0", stale: [], stale_count: 0 },
  { id: "s2", stage: "Talking", count: 0, total: "0", expected: "0", stale: [], stale_count: 0 },
];
const deal = (id: string, stage: unknown): TableRow => ({ id, cells: { st: stage } });

describe("the stage of a deal", () => {
  test("a stage of the pipeline is the deal's stage", () => {
    expect(stageOf(deal("d1", "s2"), "st", stages)).toBe("s2");
  });

  test("an empty cell, a name that is not a stage, and a number are no stage", () => {
    expect(stageOf(deal("d1", null), "st", stages)).toBeNull();
    expect(stageOf(deal("d1", "gone"), "st", stages)).toBeNull();
    expect(stageOf(deal("d1", 3), "st", stages)).toBeNull();
  });

  test("the deals of a stage keep the order of the rows", () => {
    const rows = [deal("d1", "s1"), deal("d2", "s2"), deal("d3", "s1")];
    expect(dealsIn(rows, "st", "s1").map((row) => row.id)).toEqual(["d1", "d3"]);
  });
});

describe("the value of a deal", () => {
  test("a deal with no value says so", () => {
    expect(valueText(null, "USD")).toBe("No value");
    expect(valueText(undefined, "USD")).toBe("No value");
    expect(valueText("", "USD")).toBe("No value");
  });

  test("a value in smallest units is money", () => {
    expect(valueText(120050, "USD")).toBe("$1,200.50");
    expect(valueText("500", "USD")).toBe("$5.00");
  });
});

describe("counts of deals", () => {
  test("one deal and more than one", () => {
    expect(dealCount(1)).toBe("1 deal");
    expect(dealCount(0)).toBe("0 deals");
    expect(dealCount(3)).toBe("3 deals");
  });
});
