import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, expect, test, vi } from "vitest";
import { CalendarView } from "@/components/boards/calendar";
import type { Board, CardSummary } from "@/lib/api";

const card = (over: Partial<CardSummary> & { id: string; title: string }): CardSummary => ({
  list_id: "l1",
  due_at: null,
  due_done: false,
  label_ids: [],
  people_ids: [],
  checklist: { done: 0, total: 0 },
  comment_count: 0,
  file_count: 0,
  has_description: false,
  ...over,
});

const plan = (cards: CardSummary[]): Board => ({
  id: "b1",
  title: "Plan",
  colour: "blue",
  archived: false,
  template: false,
  shared: false,
  team_id: "t1",
  role: "viewer",
  lists: [{ id: "l1", title: "To do" }],
  labels: [],
  people: [],
  cards,
});

afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllEnvs();
});

/** Shows the calendar in a time zone, with the clock set to `now`. */
function open(zone: string, now: string, cards: CardSummary[] = [], onOpen = vi.fn()) {
  vi.stubEnv("TZ", zone);
  vi.useFakeTimers({ toFake: ["Date"] });
  vi.setSystemTime(new Date(now));
  render(<CalendarView board={plan(cards)} onOpen={onOpen} />);
  return onOpen;
}

const monthName = (year: number, month: number) => new Intl.DateTimeFormat(undefined, { month: "long", year: "numeric" }).format(new Date(year, month, 1));
const dayName = (year: number, month: number, day: number) =>
  new Intl.DateTimeFormat(undefined, { weekday: "long", month: "long", day: "numeric" }).format(new Date(year, month, day));

/** The grid's table. The day numbers are its `time` elements. */
const grid = () => screen.getByRole("table");

/** The day numbers in the grid, in the order they are shown. */
function days(): string[] {
  return Array.from(grid().querySelectorAll("time")).map((time) => String(time.textContent));
}

/** The cell of a day in the grid. */
function cell(day: number): HTMLTableCellElement {
  return within(grid()).getByText(String(day)).closest("td")!;
}

test("names the month in the reader's language and starts each week on Monday", () => {
  open("UTC", "2026-03-15T12:00:00Z");
  expect(screen.getByRole("heading", { name: monthName(2026, 2) })).toBeInTheDocument();
  const weekday = new Intl.DateTimeFormat(undefined, { weekday: "long" });
  const headers = within(grid()).getAllByRole("columnheader").map((header) => header.textContent);
  // 2 January 2024 was a Monday, so these are the days from Monday to Sunday.
  expect(headers).toEqual(Array.from({ length: 7 }, (_, index) => weekday.format(new Date(2024, 0, 1 + index))));
});

test("a month that starts on a Sunday puts its 1st in the Sunday column and its 2nd in the Monday column", () => {
  // 1 March 2026 is a Sunday.
  open("UTC", "2026-03-15T12:00:00Z");
  expect(cell(1).cellIndex).toBe(6);
  expect(cell(2).cellIndex).toBe(0);
});

test("the days outside the month are shaded softly, and the days in it are not", () => {
  // 1 March 2026 is a Sunday, so 23 to 28 February are in the first row, before the 1st.
  open("UTC", "2026-03-15T12:00:00Z");
  expect(cell(1).cellIndex).toBe(6);
  expect(cell(1).parentElement!.children[0]).toHaveClass("bg-border/40");
  expect(cell(1)).not.toHaveClass("bg-border/40");
});

test("a month that starts on a Monday puts its 1st in the Monday column", () => {
  // 1 June 2026 is a Monday.
  open("UTC", "2026-06-10T12:00:00Z");
  expect(screen.getByRole("heading", { name: monthName(2026, 5) })).toBeInTheDocument();
  expect(cell(1).cellIndex).toBe(0);
});

test("the month with the daylight saving change has each of its days once, and a card on that day is on it", () => {
  // The clocks go forward on 8 March 2026 in New York, so that day is 23 hours long.
  open("America/New_York", "2026-03-15T12:00:00Z", [
    card({ id: "a", title: "Before the change", due_at: "2026-03-08T06:30:00.000Z" }),
    card({ id: "b", title: "After the change", due_at: "2026-03-08T07:30:00.000Z" }),
  ]);
  const count = new Date(2026, 3, 0).getDate();
  expect(days()).toEqual(Array.from({ length: count }, (_, index) => String(index + 1)));
  expect(within(cell(8)).getByText("Before the change")).toBeInTheDocument();
  expect(within(cell(8)).getByText("After the change")).toBeInTheDocument();
  // 8 March 2026 is a Sunday.
  expect(cell(8).cellIndex).toBe(6);
});

test("a card near midnight is on the day the person sees, not the day in UTC", () => {
  // 23:30 on 11 March in New York is 03:30 UTC on 12 March, and 00:30 on 12 March is 04:30 UTC.
  open("America/New_York", "2026-03-15T12:00:00Z", [
    card({ id: "a", title: "Late one", due_at: "2026-03-12T03:30:00.000Z" }),
    card({ id: "b", title: "Early one", due_at: "2026-03-12T04:30:00.000Z" }),
  ]);
  expect(within(cell(11)).getByText("Late one")).toBeInTheDocument();
  expect(within(cell(11)).queryByText("Early one")).toBeNull();
  expect(within(cell(12)).getByText("Early one")).toBeInTheDocument();
  expect(within(cell(12)).queryByText("Late one")).toBeNull();
});

test("a day lists its cards in the order of their due time, each with its due state in words", () => {
  open("UTC", "2026-03-15T12:00:00Z", [
    card({ id: "c", title: "Later", due_at: "2026-03-15T15:00:00Z" }),
    card({ id: "d", title: "Paid", due_at: "2026-03-15T11:00:00Z", due_done: true }),
    card({ id: "e", title: "Earlier", due_at: "2026-03-15T09:00:00Z" }),
    card({ id: "f", title: "Next week", due_at: "2026-03-20T12:00:00Z" }),
  ]);
  const day = within(cell(15));
  expect(day.getAllByRole("button").map((button) => button.textContent)).toEqual(["Earlier", "Paid", "Later"]);
  expect(day.getByText("Late")).toBeInTheDocument();
  expect(day.getByText("Done")).toBeInTheDocument();
  expect(day.getByText("Due soon")).toBeInTheDocument();
  expect(within(cell(20)).getByText("Due")).toBeInTheDocument();
});

test("a card without a due date is not on the calendar", () => {
  open("UTC", "2026-03-15T12:00:00Z", [card({ id: "a", title: "Undated" })]);
  expect(screen.queryByText("Undated")).toBeNull();
  expect(screen.getByText("No cards this month.")).toBeInTheDocument();
});

test("Previous, Next and Today move through the months and show the cards of each", async () => {
  open("UTC", "2026-01-15T12:00:00Z", [card({ id: "a", title: "February card", due_at: "2026-02-10T12:00:00Z" })]);
  await userEvent.click(screen.getByRole("button", { name: "Previous" }));
  expect(screen.getByRole("heading", { name: monthName(2025, 11) })).toBeInTheDocument();

  await userEvent.click(screen.getByRole("button", { name: "Next" }));
  await userEvent.click(screen.getByRole("button", { name: "Next" }));
  expect(screen.getByRole("heading", { name: monthName(2026, 1) })).toBeInTheDocument();
  expect(within(cell(10)).getByText("February card")).toBeInTheDocument();

  await userEvent.click(screen.getByRole("button", { name: "Next" }));
  await userEvent.click(screen.getByRole("button", { name: "Today" }));
  expect(screen.getByRole("heading", { name: monthName(2026, 0) })).toBeInTheDocument();
});

test("on a phone the days that have cards are listed, each with its cards", () => {
  open("America/New_York", "2026-03-15T12:00:00Z", [
    card({ id: "a", title: "Late one", due_at: "2026-03-12T03:30:00.000Z" }),
    card({ id: "b", title: "Early one", due_at: "2026-03-12T04:30:00.000Z" }),
    card({ id: "c", title: "Monday one", due_at: "2026-03-09T12:00:00.000Z" }),
  ]);
  const list = screen.getByRole("list", { name: "Days with cards" });
  expect(within(list).getAllByRole("heading", { level: 3 }).map((heading) => heading.textContent)).toEqual([
    dayName(2026, 2, 9),
    dayName(2026, 2, 11),
    dayName(2026, 2, 12),
  ]);
  expect(within(list).getByRole("button", { name: "Early one" })).toBeInTheDocument();
  expect(screen.queryByText("No cards this month.")).toBeNull();
});

test("a card opens from the grid and from the phone list", async () => {
  const onOpen = open("UTC", "2026-03-15T12:00:00Z", [card({ id: "x", title: "Open me", due_at: "2026-03-15T12:00:00Z" })]);
  await userEvent.click(within(grid()).getByRole("button", { name: "Open me" }));
  await userEvent.click(within(screen.getByRole("list", { name: "Days with cards" })).getByRole("button", { name: "Open me" }));
  expect(onOpen).toHaveBeenNthCalledWith(1, "x");
  expect(onOpen).toHaveBeenNthCalledWith(2, "x");
});

test("a month with no cards says so on a phone", () => {
  // 1 June 2026 is a Monday, and no card is due in June.
  open("UTC", "2026-06-10T12:00:00Z");
  expect(screen.getByText("No cards this month.")).toBeInTheDocument();
});
