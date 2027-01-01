import { describe, expect, test } from "vitest";
import { monthText, shareText } from "@/lib/crm-numbers";

describe("the numbers in words", () => {
  test("a month is its name and year, in UTC", () => {
    expect(monthText("2027-01")).toBe("Jan 2027");
    expect(monthText("2026-12")).toBe("Dec 2026");
  });

  test("a share is whole per cent", () => {
    expect(shareText(0.4)).toBe("40%");
    expect(shareText(0.666)).toBe("67%");
    expect(shareText(1)).toBe("100%");
  });
});
