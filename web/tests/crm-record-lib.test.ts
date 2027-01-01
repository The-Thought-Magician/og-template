import { describe, expect, test } from "vitest";
import type { CrmCellOut } from "@/lib/api";
import { detailOf } from "@/lib/crm-record";

const cell = (extra: Partial<CrmCellOut>): CrmCellOut => ({ column_id: "c", title: "Field", kind: "text", meaning: null, value: null, ...extra });

describe("a cell of a record", () => {
  test("an empty cell says so", () => {
    expect(detailOf(cell({ value: null }), "USD")).toEqual({ label: "Field", text: "Empty", href: null });
    expect(detailOf(cell({ value: "" }), "USD").text).toBe("Empty");
  });

  test("an email is a mailto link, and a phone a tel link", () => {
    expect(detailOf(cell({ meaning: "people.email", value: "ada@example.com" }), "USD").href).toBe("mailto:ada@example.com");
    expect(detailOf(cell({ kind: "email", value: "ada@example.com" }), "USD").href).toBe("mailto:ada@example.com");
    expect(detailOf(cell({ meaning: "people.phone", value: "+44 1234" }), "USD").href).toBe("tel:+441234");
    expect(detailOf(cell({ kind: "phone", value: "+1" }), "USD").href).toBe("tel:+1");
  });

  test("a site is a link taken as https, and a url is a link only when it is safe", () => {
    expect(detailOf(cell({ meaning: "companies.site", value: "example.com" }), "USD").href).toBe("https://example.com/");
    expect(detailOf(cell({ kind: "url", value: "https://example.com" }), "USD").href).toBe("https://example.com/");
    expect(detailOf(cell({ kind: "url", value: "javascript:alert(1)" }), "USD").href).toBeNull();
    expect(detailOf(cell({ meaning: "companies.site", value: "javascript:alert(1)" }), "USD").href).toBeNull();
  });

  test("a deal's value is money in the CRM's currency", () => {
    expect(detailOf(cell({ meaning: "deals.value", value: "120050" }), "USD").text).toBe("$1,200.50");
  });

  test("a date is its day in words, and a checkbox is yes or no", () => {
    expect(detailOf(cell({ kind: "date", value: "2027-01-05" }), "USD").text).toBe("Jan 5, 2027");
    expect(detailOf(cell({ kind: "checkbox", value: true }), "USD").text).toBe("Yes");
    expect(detailOf(cell({ kind: "checkbox", value: false, title: "Done" }), "USD").text).toBe("No");
  });

  test("any other cell is its text, with no link", () => {
    expect(detailOf(cell({ value: 12 }), "USD")).toEqual({ label: "Field", text: "12", href: null });
    expect(detailOf(cell({ value: ["a", "b"] }), "USD").text).toBe("Empty");
  });
});
