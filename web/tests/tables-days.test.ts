import { afterEach, describe, expect, test, vi } from "vitest";
import { addMonths, dayName, dayOf, monthEnd, monthName, monthStart, todayIn, weekdayName, weeksOf } from "@/lib/table-days";

afterEach(() => {
  vi.useRealTimers();
});

describe("days in a zone", () => {
  test("a day stays as it is", () => {
    expect(dayOf("2026-12-31", "Asia/Kolkata")).toBe("2026-12-31");
  });

  test("a moment is taken on the day of the zone it is read in", () => {
    expect(dayOf("2026-12-31T23:30:00Z", "UTC")).toBe("2026-12-31");
    expect(dayOf("2026-12-31T23:30:00Z", "Asia/Kolkata")).toBe("2027-01-01");
  });

  test("today is the day in the zone, which can be another day than in UTC", () => {
    vi.useFakeTimers({ toFake: ["Date"] });
    vi.setSystemTime(new Date("2026-06-01T20:00:00Z"));
    expect(todayIn("Asia/Kolkata")).toBe("2026-06-02");
    expect(todayIn("UTC")).toBe("2026-06-01");
  });
});

describe("months", () => {
  test("a month starts on its first day, and ends on its last", () => {
    expect(monthStart("2026-12-31")).toBe("2026-12-01");
    expect(monthEnd("2024-02-01")).toBe("2024-02-29");
    expect(monthEnd("2026-12-01")).toBe("2026-12-31");
  });

  test("months are added across years, backwards and forwards", () => {
    expect(addMonths("2026-12-01", 1)).toBe("2027-01-01");
    expect(addMonths("2026-01-01", -1)).toBe("2025-12-01");
    expect(addMonths("2026-01-01", 0)).toBe("2026-01-01");
  });

  test("the weeks of December 2026 start on the Monday before the 1st and mark the days outside the month", () => {
    const weeks = weeksOf("2026-12-01");
    expect(weeks).toHaveLength(5);
    expect(weeks[0][0]).toEqual({ day: "2026-11-30", inMonth: false });
    expect(weeks[0][1]).toEqual({ day: "2026-12-01", inMonth: true });
    expect(weeks[4][6]).toEqual({ day: "2027-01-03", inMonth: false });
  });

  test("a month that starts on a Monday has no days before it in its first week", () => {
    const weeks = weeksOf("2025-12-01");
    expect(weeks[0][0]).toEqual({ day: "2025-12-01", inMonth: true });
  });

  test("names of the month, the weekday and the day", () => {
    expect(monthName("2026-12-01")).toMatch(/December/);
    expect(monthName("2026-12-01")).toMatch(/2026/);
    expect(weekdayName("2026-12-01")).toMatch(/Tuesday/);
    expect(dayName("2026-12-01")).toMatch(/Tuesday/);
    expect(dayName("2026-12-01")).toMatch(/December 1/);
  });
});
