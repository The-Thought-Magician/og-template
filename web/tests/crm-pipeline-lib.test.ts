import { describe, expect, test } from "vitest";
import type { CrmStage, TableRow } from "@/lib/api";
import { companyOf, dealCount, dealsIn, dotOf, shortDay, stageOf, sumText, valueText } from "@/lib/crm-pipeline";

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
    expect(valueText(1200.5, "USD")).toBe("$1,200.50");
    // A whole amount is shown in whole units, and the cents only when there are some.
    expect(valueText("5", "USD")).toBe("$5");
    expect(valueText("5.5", "USD")).toBe("$5.50");
  });
});

describe("counts of deals", () => {
  test("one deal and more than one", () => {
    expect(dealCount(1)).toBe("1 deal");
    expect(dealCount(0)).toBe("0 deals");
    expect(dealCount(3)).toBe("3 deals");
  });
});

describe("the total of amounts", () => {
  test("decimal amounts add exactly, to the currency's smallest part", () => {
    expect(sumText(["1.5", "2.25"], 2)).toBe("3.75");
    expect(sumText(["0.1", "0.2"], 2)).toBe("0.30");
  });

  test("a whole currency has no decimals, and extra decimals past the currency's are dropped", () => {
    expect(sumText(["1", "2"], 0)).toBe("3");
    expect(sumText(["1.239"], 2)).toBe("1.23");
  });

  test("a negative total keeps its sign", () => {
    expect(sumText(["-1.5", "0.5"], 2)).toBe("-1.00");
    expect(sumText(["-0.5"], 2)).toBe("-0.50");
  });

  test("an amount with no whole part counts as nothing before the point", () => {
    expect(sumText([".5"], 2)).toBe("0.50");
  });

  test("an empty list is zero", () => {
    expect(sumText([], 2)).toBe("0.00");
  });
});

describe("the colour of a stage's dot", () => {
  test("Won is the accent, Lost the danger colour, and the others a series colour by place", () => {
    expect(dotOf("won", 0, "won", "lost")).toBe("bg-accent");
    expect(dotOf("lost", 4, "won", "lost")).toBe("bg-danger");
    expect(dotOf("a", 0, "won", "lost")).toBe("bg-series-1");
    expect(dotOf("b", 7, "won", "lost")).toBe("bg-series-2");
  });
});

describe("the day and the company of a deal", () => {
  test("a day is a short date in UTC, such as 5 Jan", () => {
    expect(shortDay("2027-01-05")).toBe("5 Jan");
  });

  test("the company is the name of the first company linked, and nothing when there is none", () => {
    expect(companyOf({ rows: [{ id: "c1", name: "Acme" }, { id: "c2", name: "Other" }], total: 2 })).toBe("Acme");
    expect(companyOf({ rows: [], total: 0 })).toBe("");
    expect(companyOf({ rows: [{ id: "c1", name: 3 }], total: 1 })).toBe("");
    expect(companyOf(null)).toBe("");
    expect(companyOf(undefined)).toBe("");
  });
});
