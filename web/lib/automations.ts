import type { Automation, AutomationRun, AutomationStep, AutomationTrigger, Board, Book, BookTable, BoardList, Person, Role } from "./api";
import { type Group, itemsOf } from "./table-filter";

export type StepKind = AutomationStep["kind"];
export type TriggerKind = AutomationTrigger["kind"];

export const MAX_STEPS = 10;
export const BOOK_STEPS: StepKind[] = ["change", "make_row", "make_card", "give", "notify", "email", "web"];
export const BOARD_STEPS: StepKind[] = ["make_card", "give", "notify", "email", "web"];
export const BOOK_TRIGGERS: TriggerKind[] = ["row_made", "row_changed", "row_matches", "date_arrives", "form_answer", "every"];
export const BOARD_TRIGGERS: TriggerKind[] = ["card_made", "card_moved", "every"];

export const STEP_NAMES: Record<StepKind, string> = {
  change: "Change cells",
  make_row: "Make a row",
  make_card: "Make a card",
  give: "Give to a person",
  notify: "Notify in the app",
  email: "Send an email",
  web: "Send to a web address",
};

export const TRIGGER_NAMES: Record<TriggerKind, string> = {
  row_made: "A row is made",
  row_changed: "Chosen columns change",
  row_matches: "A row comes to match a filter",
  date_arrives: "A date arrives",
  form_answer: "A form is answered",
  every: "A time comes round",
  card_made: "A card is made",
  card_moved: "A card is moved",
};

export const RUN_WORDS: Record<AutomationRun["state"], string> = {
  queued: "Waiting to run",
  running: "Running",
  done: "Ran",
  tested: "Tested, nothing changed",
  failed: "Failed",
  skipped: "Skipped",
};

const WEEKDAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"];

/** What a person may do with the automations of one book or board, and the names the page shows for them. */
export type Place = { kind: "book" | "board"; id: string; role: Role; people: Person[]; tables: BookTable[]; lists: BoardList[]; book: Book | null };

/** The place of a book: its tables, and its people for the steps that give or notify. */
export const bookPlace = (book: Book): Place => ({ kind: "book", id: book.id, role: book.role, people: book.people, tables: book.tables, lists: [], book });

/** The place of a board: its lists, and its people for the steps that give or notify. */
export const boardPlace = (board: Board): Place => ({ kind: "board", id: board.id, role: board.role, people: board.people, tables: [], lists: board.lists, book: null });

/** The titles of every table, column and list of the place, by id. */
export function titlesOf(place: Place): Record<string, string> {
  const titles: Record<string, string> = {};
  for (const table of place.tables) {
    titles[table.id] = table.title;
    for (const column of table.columns) titles[column.id] = column.title;
  }
  for (const list of place.lists) titles[list.id] = list.title;
  return titles;
}

/** Email and web addresses are for an owner of the team only. */
export const isOwnerStep = (kind: StepKind) => kind === "email" || kind === "web";

/** Whether a person may turn this automation on: a member, and an owner for email and web steps. */
export const mayTurnOn = (automation: Pick<Automation, "steps">, role: Role) => role === "owner" || (role === "member" && !automation.steps.some((step) => isOwnerStep(step.kind)));

/**
 * The trigger in plain words. `titles` maps the ids of tables, columns, lists and forms to their titles;
 * an id that is not there is named as not on this page.
 */
export function triggerWords(trigger: AutomationTrigger, titles: Record<string, string>): string {
  const named = (id: string | null) => (id && titles[id]) || "something not on this page";
  switch (trigger.kind) {
    case "row_made":
      return `When a row is made in ${named(trigger.table_id)}.`;
    case "row_changed":
      return `When ${trigger.columns.map(named).join(", ")} changes in a row of ${named(trigger.table_id)}.`;
    case "row_matches":
      return `When a row of ${named(trigger.table_id)} comes to match its filter.`;
    case "date_arrives":
      return `When the date in ${named(trigger.column)} arrives, in ${trigger.zone}.`;
    case "form_answer":
      return `When a form of ${named(trigger.table_id)} is answered.`;
    case "every":
      return `Every ${trigger.weekday === null ? "day" : WEEKDAYS[trigger.weekday]} at ${trigger.time}, in ${trigger.zone}.`;
    case "card_made":
      return "When a card is made.";
    case "card_moved":
      return trigger.list_id ? `When a card is moved to ${named(trigger.list_id)}.` : "When a card is moved.";
  }
}

/** What turning it on does, in words: the real steps, or the test mode that changes nothing. */
export function turnOnWords(automation: Pick<Automation, "steps" | "test">, trigger: string): string {
  if (automation.test) return "It stays in test mode: each run says what it would do and changes nothing.";
  return `It will really run. ${trigger} Then it will: ${automation.steps.map((step) => STEP_NAMES[step.kind].toLowerCase()).join(", ")}.`;
}

/** The newest run in words, or that it has never run. */
export function lastRunWords(runs: AutomationRun[]): string {
  const newest = [...runs].sort((left, right) => right.created_at.localeCompare(left.created_at))[0];
  return newest ? RUN_WORDS[newest.state] : "Never run";
}

/** The text a step may hold, with each column title in braces, as the server reads it. */
export const placeholderOf = (title: string) => `{${title}}`;

/** What the make form holds: every trigger's fields in one place, so that switching the kind keeps nothing that is not used. */
export type Form = {
  title: string;
  kind: TriggerKind;
  table: string;
  columns: string[];
  filter: Group;
  column: string;
  form: string;
  time: string;
  weekday: string;
  list: string;
  conditions: Group;
  steps: AutomationStep[];
};

export const startForm = (place: Place): Form => ({
  title: "",
  kind: place.kind === "book" ? "row_made" : "card_made",
  table: place.tables[0]?.id ?? "",
  columns: [],
  filter: { all: [] },
  column: "",
  form: "",
  time: "09:00",
  weekday: "",
  list: "",
  conditions: { all: [] },
  steps: [],
});

/** The steps a trigger may take. A time has no row or card, so it takes no step that acts on one. A book takes no card step: it has no list to pick. */
export function stepKinds(place: Place, trigger: TriggerKind): StepKind[] {
  const all = place.kind === "book" ? BOOK_STEPS.filter((kind) => kind !== "make_card") : BOARD_STEPS;
  return trigger === "every" ? all.filter((kind) => kind !== "change" && kind !== "give") : all;
}

/** The trigger the server takes, from the form's fields for its kind. */
export function triggerOf(form: Form, zone: string): AutomationTrigger {
  switch (form.kind) {
    case "row_made":
      return { kind: "row_made", table_id: form.table };
    case "row_changed":
      return { kind: "row_changed", table_id: form.table, columns: form.columns };
    case "row_matches":
      return { kind: "row_matches", table_id: form.table, filter: form.filter };
    case "date_arrives":
      return { kind: "date_arrives", table_id: form.table, column: form.column, zone };
    case "form_answer":
      return { kind: "form_answer", table_id: form.table, form_id: form.form };
    case "every":
      return { kind: "every", time: form.time, weekday: form.weekday === "" ? null : Number(form.weekday), zone };
    case "card_made":
      return { kind: "card_made" };
    case "card_moved":
      return { kind: "card_moved", list_id: form.list === "" ? null : form.list };
  }
}

/** Whether the trigger has the fields it needs. */
export function triggerReady(form: Form): boolean {
  switch (form.kind) {
    case "row_changed":
      return form.table !== "" && form.columns.length > 0;
    case "row_made":
    case "row_matches":
      return form.table !== "";
    case "date_arrives":
      return form.table !== "" && form.column !== "";
    case "form_answer":
      return form.table !== "" && form.form !== "";
    case "every":
      return form.time !== "";
    case "card_made":
    case "card_moved":
      return true;
  }
}

/** A step as it starts when its kind is chosen. The first person of the team is the one shown. */
export function freshStep(kind: StepKind, table: string, people: Person[]): AutomationStep {
  const first = people[0]?.user_id ?? "";
  switch (kind) {
    case "change":
      return { kind, cells: {} };
    case "make_row":
      return { kind, table_id: table, cells: {} };
    case "make_card":
      return { kind, list_id: "", title: "" };
    case "give":
      return { kind, user_id: first, column: null };
    case "notify":
      return { kind, user_id: first, text: "" };
    case "email":
      return { kind, column: null, user_id: first, subject: "", text: "" };
    case "web":
      return { kind, url: "", columns: [] };
  }
}

/** Whether a step has what it needs to be saved. The server checks the rest. */
export function complete(step: AutomationStep): boolean {
  switch (step.kind) {
    case "change":
      return Object.keys(step.cells).length > 0;
    case "make_row":
      return step.table_id !== "";
    case "make_card":
      return step.list_id !== "" && step.title.trim() !== "";
    case "give":
      return step.user_id !== "";
    case "notify":
      return step.user_id !== "" && step.text.trim() !== "";
    case "email":
      return (step.column !== null || step.user_id !== null) && step.subject.trim() !== "" && step.text.trim() !== "";
    case "web":
      return step.url.trim() !== "";
  }
}

/** Whether the form can be saved: a title, a trigger that is complete, and steps that are all complete. */
export const readyToSave = (form: Form) => form.title.trim() !== "" && triggerReady(form) && form.steps.length > 0 && form.steps.every(complete);

/** The conditions a book's trigger must meet when a run starts: none for a time, a board, or no condition at all. */
export function conditionsOf(form: Form, place: Place): Group | null {
  return place.kind === "book" && form.kind !== "every" && itemsOf(form.conditions).length > 0 ? form.conditions : null;
}

/** The route that lists and makes the automations of a book or board. */
export const automationsBase = (place: Place) => (place.kind === "book" ? `/api/books/${place.id}/automations` : `/api/boards/${place.id}/automations`);

/** The form an automation is changed in: its trigger, conditions and steps as they are saved. */
export function formOf(automation: Automation, place: Place): Form {
  const form: Form = { ...startForm(place), title: automation.title, conditions: automation.conditions ?? { all: [] }, steps: automation.steps };
  const trigger = automation.trigger;
  switch (trigger.kind) {
    case "row_made":
      return { ...form, kind: trigger.kind, table: trigger.table_id };
    case "row_changed":
      return { ...form, kind: trigger.kind, table: trigger.table_id, columns: trigger.columns };
    case "row_matches":
      return { ...form, kind: trigger.kind, table: trigger.table_id, filter: trigger.filter };
    case "date_arrives":
      return { ...form, kind: trigger.kind, table: trigger.table_id, column: trigger.column };
    case "form_answer":
      return { ...form, kind: trigger.kind, table: trigger.table_id, form: trigger.form_id };
    case "every":
      return { ...form, kind: trigger.kind, time: trigger.time, weekday: trigger.weekday === null ? "" : String(trigger.weekday) };
    case "card_made":
      return { ...form, kind: trigger.kind };
    case "card_moved":
      return { ...form, kind: trigger.kind, list: trigger.list_id ?? "" };
  }
}

/** Whether two values hold the same data, whatever the order of their keys. */
export function sameValue(left: unknown, right: unknown): boolean {
  return JSON.stringify(ordered(left)) === JSON.stringify(ordered(right));
}

function ordered(value: unknown): unknown {
  if (Array.isArray(value)) return value.map(ordered);
  if (value === null || typeof value !== "object") return value;
  return Object.fromEntries(Object.keys(value).sort().map((key) => [key, ordered((value as Record<string, unknown>)[key])]));
}

/** Whether saving the form changes the trigger, the conditions or the steps: those send the automation back to test mode. A title alone does not. */
export function restartsTest(form: Form, place: Place, automation: Automation, zone: string): boolean {
  return !sameValue(triggerOf(form, zone), automation.trigger) || !sameValue(conditionsOf(form, place), automation.conditions) || !sameValue(form.steps, automation.steps);
}
