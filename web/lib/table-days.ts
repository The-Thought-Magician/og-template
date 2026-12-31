/** Days are YYYY-MM-DD and are counted in UTC, so that no clock change moves a day. */

const at = (day: string) => new Date(`${day}T00:00:00Z`);
const text = (time: Date) => time.toISOString().slice(0, 10);

/** The day a stored value falls on in a zone. A day stays as it is; a moment is taken in the zone. */
export function dayOf(value: string, zone: string): string {
  if (!value.includes("T")) return value;
  return new Intl.DateTimeFormat("en-CA", { timeZone: zone, year: "numeric", month: "2-digit", day: "2-digit" }).format(new Date(value));
}

/** Today in a zone, as a day. */
export const todayIn = (zone: string) => dayOf(new Date().toISOString(), zone);

/** The first day of the month that holds a day. */
export const monthStart = (day: string) => `${day.slice(0, 8)}01`;

/** The first day of the month that is `count` months after the one that starts on `first`. */
export function addMonths(first: string, count: number): string {
  const start = at(first);
  return text(new Date(Date.UTC(start.getUTCFullYear(), start.getUTCMonth() + count, 1)));
}

/** The last day of the month that starts on `first`. */
export function monthEnd(first: string): string {
  const start = at(first);
  return text(new Date(Date.UTC(start.getUTCFullYear(), start.getUTCMonth() + 1, 0)));
}

/** The weeks of a month, Monday first. Days before and after the month are cells too, marked as outside it. */
export function weeksOf(first: string): { day: string; inMonth: boolean }[][] {
  const start = at(first);
  const year = start.getUTCFullYear();
  const month = start.getUTCMonth();
  const offset = (start.getUTCDay() + 6) % 7;
  const days = new Date(Date.UTC(year, month + 1, 0)).getUTCDate();
  const weeks = Math.ceil((offset + days) / 7);
  return Array.from({ length: weeks }, (_, week) =>
    Array.from({ length: 7 }, (_, index) => {
      const date = new Date(Date.UTC(year, month, week * 7 + index - offset + 1));
      return { day: text(date), inMonth: date.getUTCMonth() === month };
    }),
  );
}

/** The name of a month, such as "December 2026". */
export const monthName = (first: string) => new Intl.DateTimeFormat(undefined, { month: "long", year: "numeric", timeZone: "UTC" }).format(at(first));

/** The name of a weekday, such as "Monday". */
export const weekdayName = (day: string) => new Intl.DateTimeFormat(undefined, { weekday: "long", timeZone: "UTC" }).format(at(day));

/** A day with its weekday and date, such as "Monday, December 31". */
export const dayName = (day: string) => new Intl.DateTimeFormat(undefined, { weekday: "long", month: "long", day: "numeric", timeZone: "UTC" }).format(at(day));
