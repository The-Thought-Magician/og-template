import { expect, test } from "vitest";
import type { Automation, AutomationTrigger, Book, BookTable } from "@/lib/api";
import { automationsBase, bookPlace, formOf, restartsTest, sameValue, triggerOf } from "@/lib/automations";

const members: BookTable = {
  id: "t1",
  title: "Members",
  rows: 1,
  columns: [
    { id: "c1", title: "Name", kind: "text", options: {} },
    { id: "c2", title: "Start", kind: "date", options: {} },
  ],
  views: [],
};
const book: Book = {
  id: "i1",
  title: "Plan",
  colour: "blue",
  archived: false,
  team_id: "t1",
  role: "owner",
  people: [{ user_id: "u1", name: "Ada", email: "ada@example.com", role: "owner" }],
  tables: [members],
};
const place = bookPlace(book);
const automation = (over: Partial<Automation> = {}): Automation => ({
  id: "a1",
  title: "Welcome",
  book_id: "i1",
  board_id: null,
  turned_on: false,
  test: true,
  trigger: { kind: "row_made", table_id: "t1" },
  conditions: null,
  steps: [{ kind: "change", cells: { c1: "Hi" } }],
  failures: 0,
  created_at: "2026-12-31T10:00:00Z",
  ...over,
});
const zoneOf = (trigger: AutomationTrigger) => ("zone" in trigger ? trigger.zone : "UTC");

const triggers: AutomationTrigger[] = [
  { kind: "row_made", table_id: "t1" },
  { kind: "row_changed", table_id: "t1", columns: ["c1"] },
  { kind: "row_matches", table_id: "t1", filter: { all: [{ column: "c1", op: "is", value: "Ada" }] } },
  { kind: "date_arrives", table_id: "t1", column: "c2", zone: "Europe/London" },
  { kind: "form_answer", table_id: "t1", form_id: "f1" },
  { kind: "every", time: "09:30", weekday: 1, zone: "Europe/London" },
  { kind: "every", time: "08:00", weekday: null, zone: "UTC" },
  { kind: "card_made" },
  { kind: "card_moved", list_id: "l1" },
  { kind: "card_moved", list_id: null },
];

test("the base route is the automations of the book or of the board", () => {
  expect(automationsBase(place)).toBe("/api/books/i1/automations");
  expect(automationsBase({ kind: "board", id: "b1", role: "owner", people: [], tables: [], lists: [], book: null })).toBe("/api/boards/b1/automations");
});

test.each<[AutomationTrigger, object]>([
  [triggers[0], { kind: "row_made", table: "t1" }],
  [triggers[1], { kind: "row_changed", table: "t1", columns: ["c1"] }],
  [triggers[2], { kind: "row_matches", table: "t1", filter: { all: [{ column: "c1", op: "is", value: "Ada" }] } }],
  [triggers[3], { kind: "date_arrives", table: "t1", column: "c2" }],
  [triggers[4], { kind: "form_answer", table: "t1", form: "f1" }],
  [triggers[5], { kind: "every", time: "09:30", weekday: "1" }],
  [triggers[6], { kind: "every", time: "08:00", weekday: "" }],
  [triggers[7], { kind: "card_made" }],
  [triggers[8], { kind: "card_moved", list: "l1" }],
  [triggers[9], { kind: "card_moved", list: "" }],
])("the form of a %j trigger holds its own fields", (trigger, expected) => {
  expect(formOf(automation({ trigger }), place)).toMatchObject(expected);
});

test.each(triggers)("a loaded form saves the trigger it came from: %j", (trigger) => {
  expect(triggerOf(formOf(automation({ trigger }), place), zoneOf(trigger))).toEqual(trigger);
});

test("the form keeps the title, the conditions and the steps, and no conditions are an empty group", () => {
  const steps = [{ kind: "notify" as const, user_id: "u1", text: "Hi" }];
  expect(formOf(automation({ title: "Hello", steps }), place)).toMatchObject({ title: "Hello", steps, conditions: { all: [] } });
  const conditions = { all: [{ column: "c1", op: "is", value: "Ada" }] };
  expect(formOf(automation({ conditions }), place)).toMatchObject({ conditions });
});

test("sameValue compares the data, whatever the order of the keys", () => {
  expect(sameValue({ a: 1, b: [{ c: 2, d: null }] }, { b: [{ d: null, c: 2 }], a: 1 })).toBe(true);
  expect(sameValue("x", "x")).toBe(true);
  expect(sameValue([1, 2], [2, 1])).toBe(false);
  expect(sameValue({ a: 1 }, { a: 2 })).toBe(false);
  expect(sameValue(null, {})).toBe(false);
});

test("only a change of the trigger, the conditions or the steps restarts the automation", () => {
  const saved = automation({ trigger: { kind: "row_changed", table_id: "t1", columns: ["c1"] } });
  const loaded = formOf(saved, place);
  expect(restartsTest(loaded, place, saved, "UTC")).toBe(false);
  expect(restartsTest({ ...loaded, title: "Other" }, place, saved, "UTC")).toBe(false);
  expect(restartsTest({ ...loaded, columns: ["c1", "c2"] }, place, saved, "UTC")).toBe(true);
  expect(restartsTest({ ...loaded, conditions: { all: [{ column: "c1", op: "is", value: "Ada" }] } }, place, saved, "UTC")).toBe(true);
  expect(restartsTest({ ...loaded, steps: [] }, place, saved, "UTC")).toBe(true);
});

test("a time keeps its zone when it is not changed, and a different zone is a change", () => {
  const saved = automation({ trigger: { kind: "every", time: "09:30", weekday: null, zone: "Europe/London" }, steps: [{ kind: "notify", user_id: "u1", text: "Hi" }] });
  const loaded = formOf(saved, place);
  expect(restartsTest(loaded, place, saved, "Europe/London")).toBe(false);
  expect(restartsTest(loaded, place, saved, "UTC")).toBe(true);
});
