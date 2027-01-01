import { describe, expect, test } from "vitest";
import { PIE_SLICES, pieSlices, slicePath, ticksOf } from "@/lib/table-chart";

describe("pie slices", () => {
  test("up to twelve groups are all slices, largest first", () => {
    const { slices, others } = pieSlices([
      { label: "a", value: 1 },
      { label: "b", value: 3 },
      { label: "c", value: 2 },
    ]);
    expect(slices.map((slice) => slice.label)).toEqual(["b", "c", "a"]);
    expect(others).toBe(0);
  });

  test("past twelve, the smallest groups are added up into Others", () => {
    const items = Array.from({ length: PIE_SLICES + 1 }, (_, index) => ({ label: `k${index}`, value: PIE_SLICES + 1 - index }));
    const { slices, others } = pieSlices(items);
    expect(slices).toHaveLength(PIE_SLICES);
    expect(slices[PIE_SLICES - 1]).toEqual({ label: "Others", value: 2 + 1 });
    expect(others).toBe(2);
  });
});

describe("slice paths", () => {
  test("a quarter turn from the top is a short arc", () => {
    expect(slicePath(0, 0, 10, 0, Math.PI / 2)).toMatch(/^M 0 0 L 0 -10 A 10 10 0 0 1 10 /);
  });

  test("a slice of more than half the circle is a long arc", () => {
    expect(slicePath(0, 0, 10, 0, Math.PI * 1.5)).toMatch(/A 10 10 0 1 1 /);
  });
});

describe("the scale of a chart", () => {
  test("five ticks from the least to the most", () => {
    expect(ticksOf(0, 8)).toEqual([0, 2, 4, 6, 8]);
    expect(ticksOf(-4, 4)).toEqual([-4, -2, 0, 2, 4]);
  });

  test("whole numbers get whole steps, each shown once", () => {
    expect(ticksOf(0, 1)).toEqual([0, 1, 2, 3, 4]);
    expect(ticksOf(0, 2)).toEqual([0, 1, 2, 3, 4]);
    expect(ticksOf(0, 5)).toEqual([0, 2, 4, 6, 8]);
  });

  test("numbers with decimals keep their fractions", () => {
    expect(ticksOf(0, 0.5)).toEqual([0, 0.125, 0.25, 0.375, 0.5]);
  });

  test("when the two are the same, the top is one more than the bottom", () => {
    expect(ticksOf(3, 3)).toEqual([3, 4, 5, 6, 7]);
  });
});
