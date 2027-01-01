import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { expect, test } from "vitest";
import BoardPage from "@/app/boards/[id]/page";
import BookPage from "@/app/tables/[id]/page";
import type { Automation, AutomationStep, AutomationTrigger, Board, Book, BookTable, Person, Role, TableForm } from "@/lib/api";
import { url } from "./navigation";
import { config, json, open } from "./server";

type Route = () => Response;
type Routes = Record<string, Route | Route[]>;
type Check = (form: HTMLElement) => void | Promise<void>;

const SENTENCE = "After this change the automation goes back to test mode, and its waiting runs are dropped.";
const OWNER_ONLY = "Only an owner can change this automation. It sends an email or calls a web address.";

const members: BookTable = {
  id: "t1",
  title: "Members",
  rows: 1,
  columns: [
    { id: "c1", title: "Name", kind: "text", options: {} },
    { id: "c2", title: "Start", kind: "date", options: {} },
    { id: "c3", title: "Coach", kind: "person", options: {} },
  ],
  views: [{ id: "v1", title: "Grid", kind: "grid", options: {}, shared: null }],
};
const log: BookTable = {
  id: "t2",
  title: "Log",
  rows: 0,
  columns: [{ id: "p1", title: "Note", kind: "text", options: {} }],
  views: [{ id: "v2", title: "Grid", kind: "grid", options: {}, shared: null }],
};
const people: Person[] = [
  { user_id: "u1", name: "Ada", email: "ada@example.com", role: "owner" },
  { user_id: "u2", name: "Bob", email: "bob@example.com", role: "member" },
];
const book = (role: Role): Book => ({ id: "i1", title: "Plan", colour: "blue", archived: false, team_id: "t1", role, people, tables: [members, log] });
const board = (role: Role): Board => ({
  id: "i1",
  title: "Work",
  colour: "blue",
  archived: false,
  team_id: "t1",
  role,
  template: false,
  shared: false,
  lists: [{ id: "l1", title: "Todo" }],
  labels: [],
  people,
  cards: [],
});
const signUp: TableForm = { id: "f1", title: "Sign up", about: "", thanks: "", open: true, daily_limit: 0, shared: false, fields: [] };
const welcome = (over: Partial<Automation> = {}): Automation => ({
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
const card = (over: Partial<Automation> = {}): Automation => ({ ...welcome(), title: "Tell Ada", book_id: null, board_id: "i1", trigger: { kind: "card_made" }, steps: [{ kind: "notify", user_id: "u1", text: "New card" }], ...over });

/** The routes of a page with these automations. Every automation's runs are empty. */
const runsOf = (list: Automation[]): Routes => Object.fromEntries(list.map((item) => [`GET /api/automations/${item.id}/runs`, () => json([])]));

/** Opens the book with its Automations panel, where the automations are. */
async function openBook(role: Role, list: Automation[], overrides: Routes = {}) {
  url.search = "table=t1";
  const calls = open(<BookPage />, {
    "GET /api/config": () => json({ ...config, tables: true, automations: true }),
    "GET /api/books/i1": () => json(book(role)),
    "GET /api/books/i1/automations": () => json(list),
    "GET /api/books/i1/asks": () => json([]),
    "POST /api/tables/t1/query": () => json({ rows: [], total: 0, next: null }),
    "GET /api/tables/t1/forms": () => json([signUp]),
    ...runsOf(list),
    ...overrides,
  });
  await userEvent.click(await screen.findByRole("button", { name: "Automations" }));
  return calls;
}

function openBoard(role: Role, list: Automation[], overrides: Routes = {}) {
  url.search = "view=automations";
  return open(<BoardPage />, {
    "GET /api/config": () => json({ ...config, boards: true, automations: true }),
    "GET /api/boards/i1": () => json(board(role)),
    "GET /api/boards/i1/automations": () => json(list),
    ...runsOf(list),
    ...overrides,
  });
}

/** Opens the change form of the one automation on the page and returns it. */
async function openChange(): Promise<HTMLElement> {
  await userEvent.click(await screen.findByRole("button", { name: "Change" }));
  return screen.findByRole("form", { name: "Change this automation" });
}

test.each<[string, AutomationTrigger, Check]>([
  [
    "a row is made",
    { kind: "row_made", table_id: "t1" },
    (form) => {
      expect(within(form).getByLabelText("When this happens")).toHaveValue("row_made");
      expect(within(form).getByLabelText("Table")).toHaveValue("t1");
    },
  ],
  [
    "chosen columns change",
    { kind: "row_changed", table_id: "t1", columns: ["c1"] },
    (form) => {
      expect(within(form).getByRole("checkbox", { name: "Name" })).toBeChecked();
      expect(within(form).getByRole("checkbox", { name: "Start" })).not.toBeChecked();
    },
  ],
  [
    "a row comes to match a filter",
    { kind: "row_matches", table_id: "t1", filter: { all: [{ column: "c1", op: "contains", value: "Ada" }] } },
    (form) => {
      expect(within(form).getByRole("heading", { name: "Rows that match" })).toBeInTheDocument();
      const group = within(form).getByRole("group", { name: "Conditions" });
      expect(within(group).getByLabelText("Column")).toHaveValue("c1");
      expect(within(group).getByLabelText("Operator")).toHaveValue("contains");
      expect(within(group).getByLabelText("Value")).toHaveValue("Ada");
    },
  ],
  [
    "a date arrives",
    { kind: "date_arrives", table_id: "t1", column: "c2", zone: "Europe/London" },
    (form) => expect(within(form).getByLabelText("Date column")).toHaveValue("c2"),
  ],
  [
    "a form is answered",
    { kind: "form_answer", table_id: "t1", form_id: "f1" },
    async (form) => {
      await waitFor(() => expect(within(form).getByLabelText("Form")).toHaveValue("f1"));
    },
  ],
  [
    "a time comes round on a day, in its own zone",
    { kind: "every", time: "09:30", weekday: 1, zone: "Europe/London" },
    (form) => {
      expect(within(form).getByLabelText("Time")).toHaveValue("09:30");
      expect(within(form).getByLabelText("Day")).toHaveValue("1");
      expect(within(form).getByText("Time zone: Europe/London")).toBeInTheDocument();
    },
  ],
  [
    "a time comes round every day",
    { kind: "every", time: "08:00", weekday: null, zone: "UTC" },
    (form) => {
      expect(within(form).getByLabelText("Time")).toHaveValue("08:00");
      expect(within(form).getByLabelText("Day")).toHaveValue("");
    },
  ],
])("a change form loads a trigger where %s", async (_name, trigger, check) => {
  await openBook("owner", [welcome({ trigger, steps: [{ kind: "notify", user_id: "u1", text: "Hi" }] })]);
  await check(await openChange());
});

test.each<[string, AutomationTrigger, Check]>([
  ["a card is made", { kind: "card_made" }, (form) => expect(within(form).getByLabelText("When this happens")).toHaveValue("card_made")],
  ["a card is moved to a list", { kind: "card_moved", list_id: "l1" }, (form) => expect(within(form).getByLabelText("List")).toHaveValue("l1")],
  ["a card is moved to any list", { kind: "card_moved", list_id: null }, (form) => expect(within(form).getByLabelText("List")).toHaveValue("")],
])("a board's change form loads a trigger where %s", async (_name, trigger, check) => {
  openBoard("owner", [card({ trigger })]);
  await check(await openChange());
});

test.each<[string, AutomationStep, Check]>([
  [
    "change",
    { kind: "change", cells: { c1: "Hi" } },
    (step) => {
      expect(within(step).getByLabelText("Name")).toHaveValue("Hi");
      expect(within(step).getByLabelText("Start")).toHaveValue("");
    },
  ],
  [
    "make a row",
    { kind: "make_row", table_id: "t2", cells: { p1: "Gym" } },
    (step) => {
      expect(within(step).getByLabelText("Table")).toHaveValue("t2");
      expect(within(step).getByLabelText("Note")).toHaveValue("Gym");
    },
  ],
  [
    "give to a person in a column",
    { kind: "give", user_id: "u2", column: "c3" },
    (step) => {
      expect(within(step).getByLabelText("Person column of the row")).toHaveValue("c3");
      expect(within(step).getByLabelText("Give to")).toHaveValue("u2");
    },
  ],
  [
    "give to the person chosen",
    { kind: "give", user_id: "u2", column: null },
    (step) => {
      expect(within(step).getByLabelText("Person column of the row")).toHaveValue("");
      expect(within(step).getByLabelText("Give to")).toHaveValue("u2");
    },
  ],
  [
    "notify",
    { kind: "notify", user_id: "u1", text: "Hello {Name}" },
    (step) => {
      expect(within(step).getByLabelText("Notify")).toHaveValue("u1");
      expect(within(step).getByLabelText("Message")).toHaveValue("Hello {Name}");
    },
  ],
  [
    "email a chosen person",
    { kind: "email", column: null, user_id: "u2", subject: "Hi", text: "Welcome" },
    (step) => {
      expect(within(step).getByLabelText("Send to")).toHaveValue("user:u2");
      expect(within(step).getByLabelText("Subject")).toHaveValue("Hi");
      expect(within(step).getByLabelText("Text of the email")).toHaveValue("Welcome");
    },
  ],
  [
    "email the person in a column",
    { kind: "email", column: "c3", user_id: null, subject: "Hi", text: "Welcome" },
    (step) => expect(within(step).getByLabelText("Send to")).toHaveValue("column:c3"),
  ],
  [
    "send to a web address",
    { kind: "web", url: "https://hooks.example.com/x", columns: ["c1"] },
    (step) => {
      expect(within(step).getByLabelText("Web address (https)")).toHaveValue("https://hooks.example.com/x");
      expect(within(step).getByRole("checkbox", { name: "Name" })).toBeChecked();
      expect(within(step).getByRole("checkbox", { name: "Start" })).not.toBeChecked();
    },
  ],
])("a change form loads the step %s", async (_name, step, check) => {
  await openBook("owner", [welcome({ steps: [step] })]);
  const form = await openChange();
  expect(within(form).getByLabelText("Kind of step")).toHaveValue(step.kind);
  await check(within(form).getByRole("group", { name: "Step 1" }));
});

test("a board's make-a-card step loads its list and its title", async () => {
  openBoard("owner", [card({ steps: [{ kind: "make_card", list_id: "l1", title: "Call Ada" }] })]);
  const form = await openChange();
  const step = within(form).getByRole("group", { name: "Step 1" });
  expect(within(step).getByLabelText("List")).toHaveValue("l1");
  expect(within(step).getByLabelText("Title of the card")).toHaveValue("Call Ada");
});

test("saving a change of the title alone sends the same trigger and steps, and says nothing about test mode", async () => {
  const calls = await openBook("owner", [welcome()], {
    "POST /api/automations/a1": () => json({ ...welcome({ title: "Welcome 2" }), secret: null }),
    "GET /api/books/i1/automations": [() => json([welcome()]), () => json([welcome({ title: "Welcome 2" })])],
  });
  const form = await openChange();
  expect(within(form).queryByText(SENTENCE)).toBeNull();
  await userEvent.clear(within(form).getByLabelText("Title"));
  await userEvent.type(within(form).getByLabelText("Title"), "Welcome 2");
  expect(within(form).queryByText(SENTENCE)).toBeNull();
  await userEvent.click(within(form).getByRole("button", { name: "Save the change" }));
  await waitFor(() =>
    expect(calls.find((call) => call.route === "POST /api/automations/a1")?.body).toEqual({
      title: "Welcome 2",
      trigger: { kind: "row_made", table_id: "t1" },
      conditions: null,
      steps: [{ kind: "change", cells: { c1: "Hi" } }],
    }),
  );
  expect(await screen.findByText("Changed Welcome 2.")).toBeInTheDocument();
  expect(screen.queryByRole("form", { name: "Change this automation" })).toBeNull();
});

test("changing the trigger shows the sentence before saving", async () => {
  await openBook("owner", [welcome()]);
  const form = await openChange();
  await userEvent.selectOptions(within(form).getByLabelText("When this happens"), "every");
  expect(await within(form).findByText(SENTENCE)).toBeInTheDocument();
});

test("adding a condition shows the sentence, and removing it hides the sentence again", async () => {
  await openBook("owner", [welcome()]);
  const form = await openChange();
  const conditions = within(form).getByRole("group", { name: "Conditions" });
  await userEvent.click(within(conditions).getByRole("button", { name: "Add a condition" }));
  expect(await within(form).findByText(SENTENCE)).toBeInTheDocument();
  await userEvent.click(within(form).getByRole("button", { name: "Remove the condition on Name" }));
  expect(within(form).queryByText(SENTENCE)).toBeNull();
});

test("changing a step shows the sentence, and after saving the row shows that it is in test mode", async () => {
  const changed = welcome({ steps: [{ kind: "change", cells: { c1: "Hi!" } }] });
  const calls = await openBook("owner", [welcome({ test: false, turned_on: true })], {
    "POST /api/automations/a1": () => json({ ...changed, secret: null }),
    "GET /api/books/i1/automations": [() => json([welcome({ test: false, turned_on: true })]), () => json([changed])],
  });
  const form = await openChange();
  await userEvent.type(within(within(form).getByRole("group", { name: "Step 1" })).getByLabelText("Name"), "!");
  expect(await within(form).findByText(SENTENCE)).toBeInTheDocument();
  await userEvent.click(within(form).getByRole("button", { name: "Save the change" }));
  await waitFor(() => expect(calls.find((call) => call.route === "POST /api/automations/a1")?.body).toMatchObject({ steps: [{ kind: "change", cells: { c1: "Hi!" } }] }));
  expect(await screen.findByText("Changed Welcome.")).toBeInTheDocument();
  await waitFor(() => expect(screen.getByText(/Test mode/)).toBeInTheDocument());
});

test("cancel keeps the automation as it was, sends nothing, and the form starts again from it", async () => {
  const calls = await openBook("owner", [welcome()]);
  const form = await openChange();
  await userEvent.type(within(form).getByLabelText("Title"), " 2");
  await userEvent.click(within(form).getByRole("button", { name: "Cancel" }));
  expect(screen.queryByRole("form", { name: "Change this automation" })).toBeNull();
  expect(screen.getByRole("heading", { name: "Welcome" })).toBeInTheDocument();
  expect(calls.some((call) => call.route === "POST /api/automations/a1")).toBe(false);
  expect(within(await openChange()).getByLabelText("Title")).toHaveValue("Welcome");
});

test("a failed change says why, and keeps what was typed", async () => {
  await openBook("owner", [welcome()], { "POST /api/automations/a1": () => json({ detail: "The steps are not right." }, 422) });
  const form = await openChange();
  await userEvent.type(within(form).getByLabelText("Title"), " 2");
  await userEvent.click(within(form).getByRole("button", { name: "Save the change" }));
  expect(await within(form).findByRole("alert")).toHaveTextContent("The steps are not right.");
  expect(within(form).getByLabelText("Title")).toHaveValue("Welcome 2");
  expect(screen.getByRole("form", { name: "Change this automation" })).toBeInTheDocument();
});

test("a web step's secret that comes back on a change is shown once", async () => {
  const hook = welcome({ title: "Hook", steps: [{ kind: "web", url: "https://hooks.example.com/x", columns: [] }] });
  await openBook("owner", [hook], {
    "POST /api/automations/a1": () => json({ ...hook, secret: "test-key" }),
    "GET /api/books/i1/automations": [() => json([hook]), () => json([hook])],
  });
  const form = await openChange();
  await userEvent.click(within(form).getByRole("button", { name: "Save the change" }));
  expect(await screen.findByText(/Copy the secret for Hook now/)).toBeInTheDocument();
  expect(screen.queryByRole("form", { name: "Change this automation" })).toBeNull();
  await userEvent.click(screen.getByRole("button", { name: "Done" }));
  expect(screen.queryByText(/Copy the secret for Hook now/)).toBeNull();
});

test("a member changes an automation that holds no email or web step, and may not choose those steps", async () => {
  const calls = await openBook("member", [welcome({ steps: [{ kind: "notify", user_id: "u1", text: "Hello" }] })], {
    "POST /api/automations/a1": () => json({ ...welcome({ steps: [{ kind: "notify", user_id: "u1", text: "Hello" }] }), secret: null }),
  });
  const form = await openChange();
  expect(within(form).getByLabelText("Kind of step")).toHaveValue("notify");
  expect(within(form).getByRole("option", { name: "Send an email (owners only)" })).toBeDisabled();
  await userEvent.click(within(form).getByRole("button", { name: "Save the change" }));
  await waitFor(() => expect(calls.find((call) => call.route === "POST /api/automations/a1")).toBeDefined());
});

test("a member cannot change an automation that sends email, and is told so", async () => {
  await openBook("member", [welcome({ steps: [{ kind: "email", column: null, user_id: "u2", subject: "Hi", text: "Welcome" }] })]);
  expect(await screen.findByText(OWNER_ONLY)).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Change" })).toBeNull();
});

test("an owner changes an automation that calls a web address, and no owner note is shown", async () => {
  await openBook("owner", [welcome({ steps: [{ kind: "web", url: "https://hooks.example.com/x", columns: [] }] })]);
  expect(await screen.findByRole("button", { name: "Change" })).toBeInTheDocument();
  expect(screen.queryByText(OWNER_ONLY)).toBeNull();
});

test("a viewer sees no change button and no note", async () => {
  await openBook("viewer", [welcome()]);
  expect(await screen.findByRole("heading", { name: "Welcome" })).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Change" })).toBeNull();
  expect(screen.queryByText(OWNER_ONLY)).toBeNull();
});

test("a board's automation is changed through its route and shows the change", async () => {
  const calls = openBoard("owner", [card()], {
    "POST /api/automations/a1": () => json({ ...card({ trigger: { kind: "card_moved", list_id: "l1" } }), secret: null }),
    "GET /api/boards/i1/automations": [() => json([card()]), () => json([card({ trigger: { kind: "card_moved", list_id: "l1" } })])],
  });
  const form = await openChange();
  await userEvent.selectOptions(within(form).getByLabelText("When this happens"), "card_moved");
  expect(await within(form).findByText(SENTENCE)).toBeInTheDocument();
  await userEvent.click(within(form).getByRole("button", { name: "Save the change" }));
  await waitFor(() => expect(calls.find((call) => call.route === "POST /api/automations/a1")?.body).toMatchObject({ trigger: { kind: "card_moved", list_id: null } }));
  expect(await screen.findByText("Changed Tell Ada.")).toBeInTheDocument();
});

test("a failed board change keeps the form open", async () => {
  openBoard("owner", [card()], { "POST /api/automations/a1": () => json({ detail: "Not now." }, 409) });
  const form = await openChange();
  await userEvent.click(within(form).getByRole("button", { name: "Save the change" }));
  expect(await within(form).findByRole("alert")).toHaveTextContent("Not now.");
});

test.each<[string, AutomationStep]>([
  ["a web address", { kind: "web", url: "https://hooks.example.com/x", columns: [] }],
  ["a notify", { kind: "notify", user_id: "u1", text: "New card" }],
])("a board's change form holds %s step", async (_name, step) => {
  openBoard("owner", [card({ steps: [step] })]);
  const form = await openChange();
  expect(within(form).getByLabelText("Kind of step")).toHaveValue(step.kind);
});

test("a board's make-a-card step takes the list and the title that are typed", async () => {
  openBoard("owner", [card({ steps: [{ kind: "make_card", list_id: "", title: "" }] })]);
  const form = await openChange();
  const step = within(within(form).getByRole("group", { name: "Step 1" }));
  await userEvent.selectOptions(step.getByLabelText("List"), "l1");
  await userEvent.type(step.getByLabelText("Title of the card"), "Call");
  expect(step.getByLabelText("List")).toHaveValue("l1");
  expect(step.getByLabelText("Title of the card")).toHaveValue("Call");
});

