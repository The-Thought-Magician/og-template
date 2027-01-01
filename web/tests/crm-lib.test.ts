import { describe, expect, test } from "vitest";
import { daysText, dayText, decimalsOf, linkOf, moneyText, siteLink, todayUtc, toUnits } from "@/lib/crm";

describe("money", () => {
  test("a currency's decimals come from Intl", () => {
    expect(decimalsOf("JPY")).toBe(0);
    expect(decimalsOf("KWD")).toBe(3);
    expect(decimalsOf("USD")).toBe(2);
  });

  test("units are shown as money with the currency's decimals", () => {
    expect(moneyText("120050", "USD")).toBe("$1,200.50");
    expect(moneyText("1200", "JPY")).toContain("1,200");
    expect(moneyText("12345", "KWD")).toContain("12.345");
  });

  test("typed money becomes units without a float", () => {
    expect(toUnits("1,200.5", "USD")).toBe("120050");
    expect(toUnits(" 7 ", "USD")).toBe("700");
    expect(toUnits("5.", "USD")).toBe("500");
    expect(toUnits(".25", "USD")).toBe("25");
    expect(toUnits("0.05", "USD")).toBe("5");
    expect(toUnits("000", "USD")).toBe("0");
  });

  test("text that is not an amount, or has too many decimals, is refused", () => {
    expect(toUnits("", "USD")).toBeNull();
    expect(toUnits(".", "USD")).toBeNull();
    expect(toUnits("-1", "USD")).toBeNull();
    expect(toUnits("ten", "USD")).toBeNull();
    expect(toUnits("1.234", "USD")).toBeNull();
    expect(toUnits("1.5", "JPY")).toBeNull();
  });
});

describe("links from data", () => {
  test("only https, http, mailto and tel become links", () => {
    expect(linkOf("https://example.com/a")).toBe("https://example.com/a");
    expect(linkOf("http://example.com")).toBe("http://example.com/");
    expect(linkOf("mailto:ada@example.com")).toBe("mailto:ada@example.com");
    expect(linkOf("tel:+441234")).toBe("tel:+441234");
  });

  test("any other scheme, and text that is not an address, is not a link", () => {
    expect(linkOf("javascript:alert(1)")).toBeNull();
    expect(linkOf("ftp://example.com")).toBeNull();
    expect(linkOf("not an address")).toBeNull();
  });

  test("a site without a scheme is taken as https", () => {
    expect(siteLink("example.com")).toBe("https://example.com/");
    expect(siteLink("http://example.com")).toBe("http://example.com/");
    expect(siteLink("javascript:alert(1)")).toBeNull();
  });
});

describe("days", () => {
  test("today is the UTC day", () => {
    expect(todayUtc(new Date("2026-12-31T23:30:00Z"))).toBe("2026-12-31");
    expect(todayUtc().length).toBe(10);
  });

  test("a day from the API is shown in UTC", () => {
    expect(dayText("2027-01-05")).toBe("Jan 5, 2027");
  });

  test("counts of days read as words", () => {
    expect(daysText(1)).toBe("1 day");
    expect(daysText(14)).toBe("14 days");
  });
});
