import { expect, test } from "vitest";
import type { AutomationRun, AutomationStep, AutomationTrigger, Board, Book, BookTable, Person } from "@/lib/api";
import {
  BOARD_STEPS,
  BOOK_STEPS,
  boardPlace,
  bookPlace,
  complete,
  conditionsOf,
  freshStep,
  isOwnerStep,
  lastRunWords,
  mayTurnOn,
  MAX_STEPS,
  placeholderOf,
  readyToSave,
  startForm,
  stepKinds,
  titlesOf,
  triggerOf,
  triggerReady,
  triggerWords,
  turnOnWords,
} from "@/lib/automations";

const people: Person[] = [
  { user_id: "u1", name: "Ada", email: "ada@example.com", role: "owner" },
  { user_id: "u2", name: null, email: "bob@example.com", role: "member" },
];
const clients: BookTable = {
  id: "t1",
  title: "Clients",
  rows: 0,
  columns: [
    { id: "c1", title: "Name", kind: "text", options: {} },
    { id: "c2", title: "Owner", kind: "person", options: {} },
    { id: "c3", title: "Due", kind: "date", options: {} },
  ],
  views: [],
};
const book: Book = { id: "b1", title: "Gym", colour: "blue", archived: false, team_id: "tm1", role: "owner", people, tables: [clients] };
const board: Board = {
  id: "bd1",
  title: "Work",
  colour: "blue",
  archived: false,
  team_id: "tm1",
  role: "member",
  template: false,
  shared: false,
  lists: [{ id: "l1", title: "Todo" }],
  labels: [],
  people,
  cards: [],
};
const bookSide = bookPlace(book);
const boardSide = boardPlace(board);
const titles = { t1: "Clients", c1: "Name", c2: "Owner", c3: "Due", l1: "Todo" };

const change: AutomationStep = { kind: "change", cells: { c1: "Hi" } };
const makeRow: AutomationStep = { kind: "make_row", table_id: "t1", cells: {} };
const email: AutomationStep = { kind: "email", column: null, user_id: "u1", subject: "Hello", text: "Hi" };
const web: AutomationStep = { kind: "web", url: "https://hooks.example.com/x", columns: [] };

const run = (over: Partial<AutomationRun>): AutomationRun => ({ id: "r1", state: "done", depth: 0, target_id: null, what: "", created_at: "2026-12-31T10:00:00Z", ...over });

test("the places keep the book or board, its people and the names on the page", () => {
  expect(bookSide).toEqual({ kind: "book", id: "b1", role: "owner", people, tables: [clients], lists: [], book });
  expect(boardSide).toEqual({ kind: "board", id: "bd1", role: "member", people, tables: [], lists: [{ id: "l1", title: "Todo" }], book: null });
});

test("titlesOf names every table, column and list by its id", () => {
  expect(titlesOf(bookSide)).toEqual({ t1: "Clients", c1: "Name", c2: "Owner", c3: "Due" });
  expect(titlesOf(boardSide)).toEqual({ l1: "Todo" });
});

test("only an owner may use email and web steps, and a member may turn on the rest", () => {
  expect(isOwnerStep("email")).toBe(true);
  expect(isOwnerStep("web")).toBe(true);
  expect(isOwnerStep("change")).toBe(false);
  expect(mayTurnOn({ steps: [change] }, "member")).toBe(true);
  expect(mayTurnOn({ steps: [change] }, "owner")).toBe(true);
  expect(mayTurnOn({ steps: [change] }, "viewer")).toBe(false);
  expect(mayTurnOn({ steps: [email] }, "member")).toBe(false);
  expect(mayTurnOn({ steps: [web] }, "member")).toBe(false);
  expect(mayTurnOn({ steps: [email] }, "owner")).toBe(true);
});

test("each trigger reads in plain words, with the names on the page", () => {
  const words = (trigger: AutomationTrigger) => triggerWords(trigger, titles);
  expect(words({ kind: "row_made", table_id: "t1" })).toBe("When a row is made in Clients.");
  expect(words({ kind: "row_changed", table_id: "t1", columns: ["c1", "c2"] })).toBe("When Name, Owner changes in a row of Clients.");
  expect(words({ kind: "row_matches", table_id: "t1", filter: { all: [] } })).toBe("When a row of Clients comes to match its filter.");
  expect(words({ kind: "date_arrives", table_id: "t1", column: "c3", zone: "Europe/London" })).toBe("When the date in Due arrives, in Europe/London.");
  expect(words({ kind: "form_answer", table_id: "t1", form_id: "f1" })).toBe("When a form of Clients is answered.");
  expect(words({ kind: "every", time: "09:00", weekday: null, zone: "UTC" })).toBe("Every day at 09:00, in UTC.");
  expect(words({ kind: "every", time: "18:30", weekday: 0, zone: "UTC" })).toBe("Every Monday at 18:30, in UTC.");
  expect(words({ kind: "card_made" })).toBe("When a card is made.");
  expect(words({ kind: "card_moved", list_id: null })).toBe("When a card is moved.");
  expect(words({ kind: "card_moved", list_id: "l1" })).toBe("When a card is moved to Todo.");
});

test("an id that is not on the page is named as such", () => {
  expect(triggerWords({ kind: "row_made", table_id: "gone" }, titles)).toBe("When a row is made in something not on this page.");
});

test("turning on says what will really run, or that test mode changes nothing", () => {
  const trigger = "When a row is made in Clients.";
  expect(turnOnWords({ steps: [change], test: true }, trigger)).toBe("It stays in test mode: each run says what it would do and changes nothing.");
  expect(turnOnWords({ steps: [change, makeRow], test: false }, trigger)).toBe("It will really run. When a row is made in Clients. Then it will: change cells, make a row.");
});

test("the last run reads as its newest state, or as never run", () => {
  expect(lastRunWords([])).toBe("Never run");
  const older = run({ id: "a", state: "done", created_at: "2026-12-30T10:00:00Z" });
  const newer = run({ id: "b", state: "failed", created_at: "2026-12-31T10:00:00Z" });
  expect(lastRunWords([newer, older])).toBe("Failed");
  expect(lastRunWords([older, newer])).toBe("Failed");
});

test("a time has no row to act on, so it takes no change or give step", () => {
  expect(stepKinds(bookSide, "row_made")).toEqual(BOOK_STEPS.filter((kind) => kind !== "make_card"));
  expect(stepKinds(bookSide, "every")).toEqual(["make_row", "notify", "email", "web"]);
  expect(stepKinds(boardSide, "card_made")).toEqual(BOARD_STEPS);
  expect(stepKinds(boardSide, "every")).toEqual(["make_card", "notify", "email", "web"]);
});

test("a new form starts with the kind of its place", () => {
  expect(startForm(bookSide)).toMatchObject({ kind: "row_made", table: "t1", steps: [] });
  expect(startForm(boardSide)).toMatchObject({ kind: "card_made", table: "", steps: [] });
  expect(MAX_STEPS).toBe(10);
});

test("every trigger is built from its own fields", () => {
  const form = (over: Partial<ReturnType<typeof startForm>>) => ({ ...startForm(bookSide), ...over });
  const filter = { all: [{ column: "c1", op: "is", value: "x" }] };
  expect(triggerOf(form({ kind: "row_made" }), "UTC")).toEqual({ kind: "row_made", table_id: "t1" });
  expect(triggerOf(form({ kind: "row_changed", columns: ["c1"] }), "UTC")).toEqual({ kind: "row_changed", table_id: "t1", columns: ["c1"] });
  expect(triggerOf(form({ kind: "row_matches", filter }), "UTC")).toEqual({ kind: "row_matches", table_id: "t1", filter });
  expect(triggerOf(form({ kind: "date_arrives", column: "c3" }), "Asia/Kolkata")).toEqual({ kind: "date_arrives", table_id: "t1", column: "c3", zone: "Asia/Kolkata" });
  expect(triggerOf(form({ kind: "form_answer", form: "f1" }), "UTC")).toEqual({ kind: "form_answer", table_id: "t1", form_id: "f1" });
  expect(triggerOf(form({ kind: "every", time: "09:00", weekday: "" }), "UTC")).toEqual({ kind: "every", time: "09:00", weekday: null, zone: "UTC" });
  expect(triggerOf(form({ kind: "every", time: "09:00", weekday: "2" }), "UTC")).toEqual({ kind: "every", time: "09:00", weekday: 2, zone: "UTC" });
  expect(triggerOf(form({ kind: "card_made" }), "UTC")).toEqual({ kind: "card_made" });
  expect(triggerOf(form({ kind: "card_moved", list: "" }), "UTC")).toEqual({ kind: "card_moved", list_id: null });
  expect(triggerOf(form({ kind: "card_moved", list: "l1" }), "UTC")).toEqual({ kind: "card_moved", list_id: "l1" });
});

test("a trigger is ready only with the fields its kind needs", () => {
  const form = (over: Partial<ReturnType<typeof startForm>>) => ({ ...startForm(bookSide), ...over });
  expect(triggerReady(form({ kind: "row_changed", columns: [] }))).toBe(false);
  expect(triggerReady(form({ kind: "row_changed", columns: ["c1"] }))).toBe(true);
  expect(triggerReady(form({ kind: "row_changed", columns: ["c1"], table: "" }))).toBe(false);
  expect(triggerReady(form({ kind: "row_made", table: "" }))).toBe(false);
  expect(triggerReady(form({ kind: "row_matches" }))).toBe(true);
  expect(triggerReady(form({ kind: "date_arrives", column: "" }))).toBe(false);
  expect(triggerReady(form({ kind: "date_arrives", column: "c3" }))).toBe(true);
  expect(triggerReady(form({ kind: "form_answer", form: "" }))).toBe(false);
  expect(triggerReady(form({ kind: "form_answer", form: "f1" }))).toBe(true);
  expect(triggerReady(form({ kind: "every", time: "" }))).toBe(false);
  expect(triggerReady(form({ kind: "every", time: "09:00" }))).toBe(true);
  expect(triggerReady(form({ kind: "card_made" }))).toBe(true);
  expect(triggerReady(form({ kind: "card_moved" }))).toBe(true);
});

test("a new step has the fields of its kind, with the first person of the team", () => {
  expect(freshStep("change", "t1", people)).toEqual({ kind: "change", cells: {} });
  expect(freshStep("make_row", "t1", people)).toEqual({ kind: "make_row", table_id: "t1", cells: {} });
  expect(freshStep("make_card", "t1", people)).toEqual({ kind: "make_card", list_id: "", title: "" });
  expect(freshStep("give", "t1", people)).toEqual({ kind: "give", user_id: "u1", column: null });
  expect(freshStep("notify", "t1", people)).toEqual({ kind: "notify", user_id: "u1", text: "" });
  expect(freshStep("email", "t1", people)).toEqual({ kind: "email", column: null, user_id: "u1", subject: "", text: "" });
  expect(freshStep("web", "t1", people)).toEqual({ kind: "web", url: "", columns: [] });
  expect(freshStep("give", "t1", [])).toEqual({ kind: "give", user_id: "", column: null });
});

test("a step is complete when its required fields are filled", () => {
  expect(complete({ kind: "change", cells: {} })).toBe(false);
  expect(complete({ kind: "change", cells: { c1: "x" } })).toBe(true);
  expect(complete({ kind: "make_row", table_id: "", cells: {} })).toBe(false);
  expect(complete(makeRow)).toBe(true);
  expect(complete({ kind: "make_card", list_id: "", title: "x" })).toBe(false);
  expect(complete({ kind: "make_card", list_id: "l1", title: "  " })).toBe(false);
  expect(complete({ kind: "make_card", list_id: "l1", title: "Card" })).toBe(true);
  expect(complete({ kind: "give", user_id: "", column: null })).toBe(false);
  expect(complete({ kind: "give", user_id: "u1", column: null })).toBe(true);
  expect(complete({ kind: "notify", user_id: "u1", text: " " })).toBe(false);
  expect(complete({ kind: "notify", user_id: "", text: "Hi" })).toBe(false);
  expect(complete({ kind: "notify", user_id: "u1", text: "Hi" })).toBe(true);
  expect(complete({ kind: "email", column: null, user_id: null, subject: "S", text: "T" })).toBe(false);
  expect(complete({ kind: "email", column: null, user_id: "u1", subject: " ", text: "T" })).toBe(false);
  expect(complete({ kind: "email", column: null, user_id: "u1", subject: "S", text: " " })).toBe(false);
  expect(complete(email)).toBe(true);
  expect(complete({ kind: "email", column: "c2", user_id: null, subject: "S", text: "T" })).toBe(true);
  expect(complete({ kind: "web", url: " ", columns: [] })).toBe(false);
  expect(complete(web)).toBe(true);
});

test("a form can be saved with a title, a ready trigger and complete steps", () => {
  const ready = { ...startForm(bookSide), title: "Welcome", steps: [change] };
  expect(readyToSave(ready)).toBe(true);
  expect(readyToSave({ ...ready, title: "  " })).toBe(false);
  expect(readyToSave({ ...ready, table: "" })).toBe(false);
  expect(readyToSave({ ...ready, steps: [] })).toBe(false);
  expect(readyToSave({ ...ready, steps: [{ kind: "change", cells: {} }] })).toBe(false);
});

test("conditions are sent for a book's row trigger only, and only when there are some", () => {
  const some = { all: [{ column: "c1", op: "is", value: "x" }] };
  const form = { ...startForm(bookSide), conditions: some };
  expect(conditionsOf(form, bookSide)).toEqual(some);
  expect(conditionsOf(startForm(bookSide), bookSide)).toBeNull();
  expect(conditionsOf({ ...form, kind: "every" }, bookSide)).toBeNull();
  expect(conditionsOf({ ...form, kind: "card_made" }, boardSide)).toBeNull();
});

test("the step placeholder is the column title in braces", () => {
  expect(placeholderOf("Name")).toBe("{Name}");
});
