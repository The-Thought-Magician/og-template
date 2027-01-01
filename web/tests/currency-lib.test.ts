import { describe, expect, test } from "vitest";
import { localeOf } from "@/lib/currency";

describe("how a currency's numbers are grouped", () => {
  test("rupees are grouped as in India", () => {
    expect(localeOf("INR")).toBe("en-IN");
  });

  test("other currencies use the reader's own browser setting", () => {
    expect(localeOf("USD")).toBeUndefined();
  });
});
