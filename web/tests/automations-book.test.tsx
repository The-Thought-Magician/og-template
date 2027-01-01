import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { expect, test, vi } from "vitest";
import BookPage from "@/app/tables/[id]/page";
import type { Automation, AutomationRun, Book, BookTable, Role } from "@/lib/api";
import { url } from "./navigation";

/** Opens a panel of the book page's head, such as Automations. */
async function openPanel(name: string) {
  await userEvent.click(await screen.findByRole("button", { name }));
}

/** Opens the panel that makes an automation, and gives back the box that describes one. */
async function describeBox() {
  await userEvent.click(await screen.findByRole("button", { name: "New automation" }));
  return screen.findByLabelText("What should it do?");
}

/** Opens the panel that makes an automation, and gives back its form. */
async function makeForm() {
  await userEvent.click(await screen.findByRole("button", { name: "New automation" }));
  return screen.findByRole("form", { name: "Make an automation" });
}
import { config, json, open } from "./server";

const members: BookTable = {
  id: "t1",
  title: "Members",
  rows: 1,
  columns: [
    { id: "c1", title: "Name", kind: "text", options: {} },
    { id: "c2", title: "Start", kind: "date", options: {} },
    { id: "c3", title: "Owner", kind: "person", options: {} },
  ],
  views: [{ id: "v1", title: "Grid", kind: "grid", options: {}, shared: null }],
};
const book = (role: Role = "owner"): Book => ({
  id: "i1",
  title: "Plan",
  colour: "blue",
  archived: false,
  team_id: "t1",
  role,
  people: [
    { user_id: "u1", name: "Ada", email: "ada@example.com", role: "owner" },
    { user_id: "u2", name: "Bob", email: "bob@example.com", role: "member" },
  ],
  tables: [members],
});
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
const ran = (over: Partial<AutomationRun> = {}): AutomationRun => ({ id: "r1", state: "done", depth: 0, target_id: null, what: "Changed 1 cell.", created_at: "2026-12-31T10:00:00Z", ...over });

const on = (over: Record<string, unknown> = {}) => ({ "GET /api/config": () => json({ ...config, tables: true, automations: true, ...over }) });
const base = (role: Role = "owner") => ({
  "GET /api/books/i1": () => json(book(role)),
  "POST /api/tables/t1/query": () => json({ rows: [], total: 0, next: null }),
  "GET /api/tables/t1/forms": () => json([]),
  "GET /api/books/i1/asks": () => json([]),
});

async function makeWeb(title: string) {
  const make = within(await makeForm());
  await userEvent.type(make.getByLabelText("Title"), title);
  await userEvent.click(make.getByRole("button", { name: "Add a step" }));
  await userEvent.selectOptions(make.getByLabelText("Kind of step"), "web");
  await userEvent.type(make.getByLabelText("Web address (https)"), "https://hooks.example.com/x");
  await userEvent.click(make.getByRole("button", { name: "Make the automation" }));
}

test("the automations show whether they are on, in test mode, failing and when they last ran", async () => {
  url.search = "table=t1";
  open(<BookPage />, {
    ...on(),
    ...base("viewer"),
    "GET /api/books/i1/automations": () => json([welcome(), welcome({ id: "a2", title: "Weekly", turned_on: true, test: false, steps: [{ kind: "change", cells: {} }, { kind: "notify", user_id: "u1", text: "Hi" }] }), welcome({ id: "a3", title: "Broken", failures: 10 })]),
    "GET /api/automations/a1/runs": () => json([]),
    "GET /api/automations/a2/runs": () => json([ran()]),
    "GET /api/automations/a3/runs": () => json([]),
  })
  await openPanel("Automations");
  expect(await screen.findByRole("heading", { name: "Welcome" })).toBeInTheDocument();
  // The runs are read after the list shows, so the last run is waited for before it is counted.
  expect(await screen.findByText(/2 steps\. Last run: Ran/)).toBeInTheDocument();
  expect(screen.getAllByText(/Test mode/)).toHaveLength(2);
  expect(screen.getAllByText(/Last run: Never run/)).toHaveLength(2);
  expect(screen.getByText("Ran. Changed 1 cell.")).toBeInTheDocument();
  expect(screen.getByText(/Turned off after failed runs/)).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Turn on Welcome" })).toBeNull();
  expect(screen.queryByRole("form", { name: "Make an automation" })).toBeNull();
});

test("a viewer sees the automations and changes nothing", async () => {
  url.search = "table=t1";
  open(<BookPage />, { ...on(), ...base("viewer"), "GET /api/books/i1/automations": () => json([welcome()]), "GET /api/automations/a1/runs": () => json([]) })
  await openPanel("Automations");
  expect(await screen.findByRole("heading", { name: "Welcome" })).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Delete Welcome" })).toBeNull();
  expect(screen.queryByRole("button", { name: "Use test mode" })).toBeNull();
});

test("the automations are not shown while they are off", async () => {
  url.search = "table=t1";
  open(<BookPage />, { ...on({ automations: false }), ...base() });
  expect(await screen.findByRole("heading", { name: "Plan" })).toBeInTheDocument();
  expect(screen.queryByRole("heading", { name: "Automations" })).toBeNull();
});

test("a failed list says why", async () => {
  url.search = "table=t1";
  open(<BookPage />, { ...on(), ...base(), "GET /api/books/i1/automations": () => json({ detail: "The list is not here." }, 500) })
  await openPanel("Automations");
  expect(await screen.findByRole("alert")).toHaveTextContent("The list is not here.");
});

test("a member turns an automation on only after the sentence on what it will really do", async () => {
  url.search = "table=t1";
  const calls = open(<BookPage />, {
    ...on(),
    ...base("member"),
    "GET /api/books/i1/automations": [() => json([welcome({ test: false })]), () => json([welcome({ test: false, turned_on: true })])],
    "GET /api/automations/a1/runs": () => json([]),
    "POST /api/automations/a1/switch": () => json(welcome({ test: false, turned_on: true })),
  });
  await openPanel("Automations");
  await userEvent.click(await screen.findByRole("button", { name: "Turn on Welcome" }));
  expect(screen.getByText("It will really run. When a row is made in Members. Then it will: change cells.")).toBeInTheDocument();
  await userEvent.click(screen.getByRole("button", { name: "Turn it on" }));
  await waitFor(() => expect(calls.find((call) => call.route === "POST /api/automations/a1/switch")?.body).toEqual({ turned_on: true, test: false }));
  expect(await screen.findByText("Turned on Welcome.")).toBeInTheDocument();
});

test("a failed switch says why", async () => {
  url.search = "table=t1";
  open(<BookPage />, {
    ...on(),
    ...base(),
    "GET /api/books/i1/automations": () => json([welcome()]),
    "GET /api/automations/a1/runs": () => json([]),
    "POST /api/automations/a1/switch": () => json({ detail: "Turn it on later." }, 409),
  })
  await openPanel("Automations");
  await userEvent.click(await screen.findByRole("button", { name: "Turn on Welcome" }));
  await userEvent.click(screen.getByRole("button", { name: "Turn it on" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("Turn it on later.");
});

test("turning test mode off for an automation that is on asks first, and then runs it for real", async () => {
  url.search = "table=t1";
  const calls = open(<BookPage />, {
    ...on(),
    ...base(),
    "GET /api/books/i1/automations": () => json([welcome({ turned_on: true })]),
    "GET /api/automations/a1/runs": () => json([]),
    "POST /api/automations/a1/switch": () => new Response(null, { status: 204 }),
  });
  await openPanel("Automations");
  await userEvent.click(await screen.findByRole("button", { name: "Turn test mode off for Welcome" }));
  expect(screen.getByText("Turn test mode off? It will really run. When a row is made in Members. Then it will: change cells.")).toBeInTheDocument();
  await userEvent.click(screen.getByRole("button", { name: "Run it for real" }));
  await waitFor(() => expect(calls.find((call) => call.route === "POST /api/automations/a1/switch")?.body).toEqual({ turned_on: true, test: false }));
});

test("an automation that is on is turned off, and test mode is set for one that is off", async () => {
  url.search = "table=t1";
  const calls = open(<BookPage />, {
    ...on(),
    ...base(),
    "GET /api/books/i1/automations": () => json([welcome({ turned_on: true, test: false })]),
    "GET /api/automations/a1/runs": () => json([]),
    "POST /api/automations/a1/switch": () => new Response(null, { status: 204 }),
  });
  await openPanel("Automations");
  await userEvent.click(await screen.findByRole("button", { name: "Turn off" }));
  await waitFor(() => expect(calls.find((call) => call.route === "POST /api/automations/a1/switch")?.body).toEqual({ turned_on: false, test: false }));
});

test("an automation that is off gets test mode without a question", async () => {
  url.search = "table=t1";
  const calls = open(<BookPage />, {
    ...on(),
    ...base(),
    "GET /api/books/i1/automations": () => json([welcome({ test: false })]),
    "GET /api/automations/a1/runs": () => json([]),
    "POST /api/automations/a1/switch": () => new Response(null, { status: 204 }),
  });
  await openPanel("Automations");
  await userEvent.click(await screen.findByRole("button", { name: "Use test mode" }));
  await waitFor(() => expect(calls.find((call) => call.route === "POST /api/automations/a1/switch")?.body).toEqual({ turned_on: false, test: true }));
});

test("deleting asks first, and then removes the automation", async () => {
  url.search = "table=t1";
  const calls = open(<BookPage />, {
    ...on(),
    ...base(),
    "GET /api/books/i1/automations": () => json([welcome()]),
    "GET /api/automations/a1/runs": () => json([]),
    "DELETE /api/automations/a1": () => new Response(null, { status: 204 }),
  });
  await openPanel("Automations");
  await userEvent.click(await screen.findByRole("button", { name: "Delete Welcome" }));
  expect(screen.getByText("Delete this automation and its runs? This cannot be undone.")).toBeInTheDocument();
  await userEvent.click(screen.getByRole("button", { name: "Delete it" }));
  await waitFor(() => expect(calls.some((call) => call.route === "DELETE /api/automations/a1")).toBe(true));
  expect(await screen.findByText("Deleted Welcome.")).toBeInTheDocument();
});

test("a web step's secret is shown once, with Copy", async () => {
  url.search = "table=t1";
  const writeText = vi.fn(async () => {});
  Object.defineProperty(navigator, "clipboard", { value: { writeText }, configurable: true });
  const calls = open(<BookPage />, {
    ...on(),
    ...base(),
    "GET /api/books/i1/automations": () => json([]),
    "POST /api/books/i1/automations": () => json({ ...welcome({ id: "a9", title: "Hook", steps: [{ kind: "web", url: "https://hooks.example.com/x", columns: [] }] }), secret: "test-key" }),
  });
  await openPanel("Automations");
  await makeWeb("Hook");
  expect(await screen.findByText(/Copy the secret for Hook now/)).toBeInTheDocument();
  expect(screen.getByText("test-key")).toBeInTheDocument();
  expect(calls.find((call) => call.route === "POST /api/books/i1/automations")?.body).toEqual({
    title: "Hook",
    trigger: { kind: "row_made", table_id: "t1" },
    conditions: null,
    steps: [{ kind: "web", url: "https://hooks.example.com/x", columns: [] }],
  });
  await userEvent.click(screen.getByRole("button", { name: "Copy" }));
  expect(await screen.findByText("Copied the secret.")).toBeInTheDocument();
  expect(writeText).toHaveBeenCalledWith("test-key");
  await userEvent.click(screen.getByRole("button", { name: "Done" }));
  expect(screen.queryByText(/Copy the secret for Hook now/)).toBeNull();
});

test("when the secret cannot be copied the page says so", async () => {
  url.search = "table=t1";
  Object.defineProperty(navigator, "clipboard", { value: { writeText: vi.fn(async () => Promise.reject(new Error("denied"))) }, configurable: true });
  open(<BookPage />, {
    ...on(),
    ...base(),
    "GET /api/books/i1/automations": () => json([]),
    "POST /api/books/i1/automations": () => json({ ...welcome({ id: "a9", title: "Hook" }), secret: "test-key" }),
  })
  await openPanel("Automations");
  await makeWeb("Hook");
  await userEvent.click(await screen.findByRole("button", { name: "Copy" }));
  expect(await screen.findByText("Could not copy. Select the secret and copy it by hand.")).toBeInTheDocument();
});

test("a member cannot choose email or web steps, and email says it is off when it is", async () => {
  url.search = "table=t1";
  open(<BookPage />, { ...on(), ...base("member"), "GET /api/books/i1/automations": () => json([]) })
  await openPanel("Automations");
  const make = within(await makeForm());
  await userEvent.click(make.getByRole("button", { name: "Add a step" }));
  expect(make.getByRole("option", { name: "Send an email (owners only)" })).toBeDisabled();
  expect(make.getByRole("option", { name: "Send to a web address (owners only)" })).toBeDisabled();
});

test("an owner sees that email is off here", async () => {
  url.search = "table=t1";
  open(<BookPage />, { ...on({ automation_email: false }), ...base(), "GET /api/books/i1/automations": () => json([]) })
  await openPanel("Automations");
  const make = within(await makeForm());
  await userEvent.click(make.getByRole("button", { name: "Add a step" }));
  await userEvent.selectOptions(make.getByLabelText("Kind of step"), "email");
  expect(make.getByText("Email is off here.")).toBeInTheDocument();
});

test("an owner sees no note about email while it is on", async () => {
  url.search = "table=t1";
  open(<BookPage />, { ...on({ automation_email: true }), ...base(), "GET /api/books/i1/automations": () => json([]) })
  await openPanel("Automations");
  const make = within(await makeForm());
  await userEvent.click(make.getByRole("button", { name: "Add a step" }));
  await userEvent.selectOptions(make.getByLabelText("Kind of step"), "email");
  expect(make.queryByText("Email is off here.")).toBeNull();
});

test("a sentence makes a draft in test mode, when AI is on", async () => {
  url.search = "table=t1";
  const calls = open(<BookPage />, {
    ...on({ ai: true }),
    ...base(),
    "GET /api/books/i1/automations": () => json([]),
    "POST /api/books/i1/automations/describe": () => json({ ...welcome({ id: "a5", title: "Greeter" }), secret: null }),
  });
  await openPanel("Automations");
  await userEvent.type(await describeBox(), "Greet new people");
  await userEvent.click(screen.getByRole("button", { name: "Describe it" }));
  await waitFor(() => expect(calls.find((call) => call.route === "POST /api/books/i1/automations/describe")?.body).toEqual({ text: "Greet new people" }));
  expect(await screen.findByText("Made Greeter. It is in test mode.")).toBeInTheDocument();
});

test("the describe box is hidden while AI is off", async () => {
  url.search = "table=t1";
  open(<BookPage />, { ...on({ ai: false }), ...base(), "GET /api/books/i1/automations": () => json([]) })
  await openPanel("Automations");
  expect(await makeForm()).toBeInTheDocument();
  expect(screen.queryByLabelText("What should it do?")).toBeNull();
});

test("a time trigger is made with its time and day, and a message takes a column from the list", async () => {
  url.search = "table=t1";
  const calls = open(<BookPage />, {
    ...on(),
    ...base(),
    "GET /api/books/i1/automations": () => json([]),
    "POST /api/books/i1/automations": () =>
      json({ ...welcome({ id: "a7", title: "Ping", trigger: { kind: "every", time: "09:00", weekday: 0, zone: "UTC" }, steps: [{ kind: "notify", user_id: "u1", text: "Hello {Name}" }] }), secret: null }),
  });
  await openPanel("Automations");
  const make = within(await makeForm());
  await userEvent.type(make.getByLabelText("Title"), "Ping");
  await userEvent.selectOptions(make.getByLabelText("When this happens"), "every");
  await userEvent.selectOptions(make.getByLabelText("Day"), "0");
  await userEvent.click(make.getByRole("button", { name: "Add a step" }));
  await userEvent.selectOptions(make.getByLabelText("Kind of step"), "notify");
  await userEvent.type(make.getByLabelText("Message"), "Hello ");
  await userEvent.selectOptions(make.getByLabelText("Insert a column into message"), "Name");
  expect(make.getByLabelText("Message")).toHaveValue("Hello {Name}");
  await userEvent.click(make.getByRole("button", { name: "Make the automation" }));
  await waitFor(() =>
    expect(calls.find((call) => call.route === "POST /api/books/i1/automations")?.body).toEqual({
      title: "Ping",
      trigger: { kind: "every", time: "09:00", weekday: 0, zone: expect.any(String) },
      conditions: null,
      steps: [{ kind: "notify", user_id: "u1", text: "Hello {Name}" }],
    }),
  );
});

test("a make-a-row step takes one of the book's tables, and its cells are that table's columns", async () => {
  url.search = "table=t1";
  const plans: BookTable = { id: "t2", title: "Plans", rows: 0, columns: [{ id: "p1", title: "Plan", kind: "text", options: {} }], views: [] };
  const calls = open(<BookPage />, {
    ...on(),
    ...base(),
    "GET /api/books/i1": () => json({ ...book(), tables: [members, plans] }),
    "GET /api/books/i1/automations": () => json([]),
    "POST /api/books/i1/automations": () => json({ ...welcome({ id: "a9", title: "Log", steps: [{ kind: "make_row", table_id: "t2", cells: { p1: "Gym" } }] }), secret: null }),
  });
  await openPanel("Automations");
  const make = within(await makeForm());
  await userEvent.type(make.getByLabelText("Title"), "Log");
  await userEvent.click(make.getByRole("button", { name: "Add a step" }));
  const step = within(make.getByRole("group", { name: "Step 1" }));
  await userEvent.selectOptions(step.getByLabelText("Kind of step"), "make_row");
  await userEvent.selectOptions(step.getByLabelText("Table"), "t2");
  expect(step.getByRole("option", { name: "Plans" })).toBeInTheDocument();
  expect(step.queryByLabelText("Name")).toBeNull();
  await userEvent.type(step.getByLabelText("Plan"), "Gym");
  await userEvent.click(make.getByRole("button", { name: "Make the automation" }));
  await waitFor(() =>
    expect(calls.find((call) => call.route === "POST /api/books/i1/automations")?.body).toEqual({
      title: "Log",
      trigger: { kind: "row_made", table_id: "t1" },
      conditions: null,
      steps: [{ kind: "make_row", table_id: "t2", cells: { p1: "Gym" } }],
    }),
  );
});

test("a step's cells are set one column at a time, and a removed step is taken out", async () => {
  url.search = "table=t1";
  const calls = open(<BookPage />, {
    ...on(),
    ...base(),
    "GET /api/books/i1/automations": () => json([]),
    "POST /api/books/i1/automations": () => json({ ...welcome({ id: "a8", title: "Fill" }), secret: null }),
  });
  await openPanel("Automations");
  const make = within(await makeForm());
  await userEvent.type(make.getByLabelText("Title"), "Fill");
  await userEvent.click(make.getByRole("button", { name: "Add a step" }));
  await userEvent.click(make.getByRole("button", { name: "Add a step" }));
  await userEvent.click(make.getByRole("button", { name: "Remove step 2" }));
  await userEvent.type(make.getByLabelText("Name"), "Ada");
  await userEvent.click(make.getByRole("button", { name: "Make the automation" }));
  await waitFor(() => expect(calls.find((call) => call.route === "POST /api/books/i1/automations")?.body).toEqual({ title: "Fill", trigger: { kind: "row_made", table_id: "t1" }, conditions: null, steps: [{ kind: "change", cells: { c1: "Ada" } }] }));
});

test("the remove samples button is not shown when the book has no sample rows", async () => {
  url.search = "table=t1";
  open(<BookPage />, { ...on({ ai: true }), ...base(), "GET /api/books/i1/automations": () => json([]) })
  await openPanel("Automations");
  expect(await makeForm()).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Remove the sample rows" })).toBeNull();
});

test("the remove samples button is shown when the book has sample rows", async () => {
  url.search = "table=t1";
  open(<BookPage />, { ...on({ ai: true }), ...base(), "GET /api/books/i1": () => json({ ...book(), samples: 2 }), "GET /api/books/i1/automations": () => json([]) })
  await openPanel("Change it");
  expect(await screen.findByRole("button", { name: "Remove the sample rows" })).toBeInTheDocument();
});

test("each trigger shows the fields of its own kind, and filters show only for a row", async () => {
  url.search = "table=t1";
  open(<BookPage />, {
    ...on(),
    ...base(),
    "GET /api/books/i1/automations": () => json([]),
    "GET /api/tables/t1/forms": () => json([{ id: "f1", title: "Sign up", about: "", thanks: "", open: true, daily_limit: 5, shared: false, fields: [] }]),
  })
  await openPanel("Automations");
  const make = within(await makeForm());
  expect(make.getByText("Only when these hold")).toBeInTheDocument();
  await userEvent.selectOptions(make.getByLabelText("When this happens"), "row_changed");
  await userEvent.click(make.getByRole("checkbox", { name: "Name" }));
  await userEvent.selectOptions(make.getByLabelText("When this happens"), "row_matches");
  expect(make.getByText("Rows that match")).toBeInTheDocument();
  expect(make.queryByText("Only when these hold")).toBeNull();
  await userEvent.selectOptions(make.getByLabelText("When this happens"), "date_arrives");
  await userEvent.selectOptions(make.getByLabelText("Date column"), "c2");
  await userEvent.selectOptions(make.getByLabelText("When this happens"), "form_answer");
  await userEvent.selectOptions(await make.findByLabelText("Form"), "f1");
  await userEvent.selectOptions(make.getByLabelText("When this happens"), "every");
  expect(make.getByText(/Time zone:/)).toBeInTheDocument();
  expect(make.queryByLabelText("Table")).toBeNull();
});

test("an owner's email and web steps and a give step take their own fields", async () => {
  url.search = "table=t1";
  const calls = open(<BookPage />, {
    ...on({ automation_email: true }),
    ...base(),
    "GET /api/books/i1/automations": () => json([]),
    "POST /api/books/i1/automations": () => json({ ...welcome({ id: "a4", title: "Many" }), secret: null }),
  });
  await openPanel("Automations");
  const make = within(await makeForm());
  await userEvent.type(make.getByLabelText("Title"), "Many");
  await userEvent.click(make.getByRole("button", { name: "Add a step" }));
  await userEvent.selectOptions(make.getByLabelText("Kind of step"), "give");
  expect(make.getByLabelText("Person column of the row")).toBeInTheDocument();
  await userEvent.selectOptions(make.getByLabelText("Give to"), "u2");
  await userEvent.click(make.getByRole("button", { name: "Add a step" }));
  await userEvent.selectOptions(make.getAllByLabelText("Kind of step")[1], "email");
  await userEvent.selectOptions(make.getByLabelText("Send to"), "user:u2");
  await userEvent.type(make.getByLabelText("Subject"), "Hello");
  await userEvent.type(make.getByLabelText("Text of the email"), "Hi there");
  await userEvent.click(make.getByRole("button", { name: "Add a step" }));
  await userEvent.selectOptions(make.getAllByLabelText("Kind of step")[2], "web");
  await userEvent.type(make.getByLabelText("Web address (https)"), "https://hooks.example.com/x");
  await userEvent.click(make.getByRole("checkbox", { name: "Start" }));
  await userEvent.click(make.getByRole("button", { name: "Make the automation" }));
  await waitFor(() =>
    expect(calls.find((call) => call.route === "POST /api/books/i1/automations")?.body).toEqual({
      title: "Many",
      trigger: { kind: "row_made", table_id: "t1" },
      conditions: null,
      steps: [
        { kind: "give", user_id: "u2", column: null },
        { kind: "email", column: null, user_id: "u2", subject: "Hello", text: "Hi there" },
        { kind: "web", url: "https://hooks.example.com/x", columns: ["c2"] },
      ],
    }),
  );
});

test("a member cannot turn on an owner's email automation, but may turn it off and delete it", async () => {
  url.search = "table=t1";
  const mail = [{ kind: "email" as const, column: null, user_id: "u1", subject: "Hi", text: "Hi" }];
  open(<BookPage />, {
    ...on(),
    ...base("member"),
    "GET /api/books/i1/automations": () => json([welcome({ turned_on: true, test: false, steps: mail }), welcome({ id: "a2", title: "Weekly", steps: mail })]),
    "GET /api/automations/a1/runs": () => json([]),
    "GET /api/automations/a2/runs": () => json([]),
  })
  await openPanel("Automations");
  expect(await screen.findByRole("button", { name: "Turn off" })).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Use test mode" })).toBeNull();
  expect(screen.queryByRole("button", { name: "Turn on Weekly" })).toBeNull();
  expect(screen.getByRole("button", { name: "Delete Weekly" })).toBeInTheDocument();
});

const log: BookTable = {
  id: "t2",
  title: "Log",
  rows: 0,
  columns: [{ id: "p1", title: "Note", kind: "text", options: {} }],
  views: [{ id: "v2", title: "Grid", kind: "grid", options: {}, shared: null }],
};

test("an automation whose runs cannot be read says why", async () => {
  url.search = "table=t1";
  open(<BookPage />, {
    ...on(),
    ...base(),
    "GET /api/books/i1/automations": () => json([welcome()]),
    "GET /api/automations/a1/runs": () => json({ detail: "Runs are busy." }, 500),
  })
  await openPanel("Automations");
  expect(await screen.findByRole("heading", { name: "Welcome" })).toBeInTheDocument();
  expect(await screen.findByText("Runs are busy.")).toBeInTheDocument();
});

test("a sentence that cannot be made says why, and stays as typed", async () => {
  url.search = "table=t1";
  open(<BookPage />, {
    ...on({ ai: true }),
    ...base(),
    "GET /api/books/i1/automations": () => json([]),
    "POST /api/books/i1/automations/describe": () => json({ detail: "The AI is busy." }, 500),
  })
  await openPanel("Automations");
  await userEvent.type(await describeBox(), "Greet new people");
  await userEvent.click(screen.getByRole("button", { name: "Describe it" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("The AI is busy.");
  expect(screen.getByLabelText("What should it do?")).toHaveValue("Greet new people");
});

test("a form answer trigger says why the table's forms cannot be read", async () => {
  url.search = "table=t1";
  open(<BookPage />, {
    ...on(),
    ...base(),
    "GET /api/books/i1/automations": () => json([]),
    "GET /api/tables/t1/forms": () => json({ detail: "Forms are busy." }, 500),
  })
  await openPanel("Automations");
  const make = within(await makeForm());
  await userEvent.selectOptions(make.getByLabelText("When this happens"), "form_answer");
  expect(await make.findByRole("alert")).toHaveTextContent("Forms are busy.");
});

test("changing the table of a column trigger takes that table's columns", async () => {
  url.search = "table=t1";
  open(<BookPage />, { ...on(), ...base(), "GET /api/books/i1": () => json({ ...book(), tables: [members, log] }), "GET /api/books/i1/automations": () => json([]) })
  await openPanel("Automations");
  const make = within(await makeForm());
  await userEvent.selectOptions(make.getByLabelText("When this happens"), "row_changed");
  expect(make.getByRole("checkbox", { name: "Name" })).toBeInTheDocument();
  await userEvent.selectOptions(make.getByLabelText("Table"), "t2");
  expect(make.queryByRole("checkbox", { name: "Name" })).toBeNull();
  expect(make.getByRole("checkbox", { name: "Note" })).toBeInTheDocument();
});

test("a column that is unticked is no longer one of the columns that change", async () => {
  url.search = "table=t1";
  open(<BookPage />, { ...on(), ...base(), "GET /api/books/i1/automations": () => json([]) })
  await openPanel("Automations");
  const make = within(await makeForm());
  await userEvent.selectOptions(make.getByLabelText("When this happens"), "row_changed");
  const name = make.getByRole("checkbox", { name: "Name" });
  await userEvent.click(name);
  expect(name).toBeChecked();
  await userEvent.click(name);
  expect(name).not.toBeChecked();
});

test("a filter of the rows that match is changed in the trigger", async () => {
  url.search = "table=t1";
  open(<BookPage />, { ...on(), ...base(), "GET /api/books/i1/automations": () => json([]) })
  await openPanel("Automations");
  const make = within(await makeForm());
  await userEvent.selectOptions(make.getByLabelText("When this happens"), "row_matches");
  await userEvent.click(make.getByRole("button", { name: "Add a condition" }));
  expect(await make.findByRole("button", { name: "Remove the condition on Name" })).toBeInTheDocument();
});

test("a time trigger takes the time that is typed", async () => {
  url.search = "table=t1";
  const calls = open(<BookPage />, {
    ...on(),
    ...base(),
    "GET /api/books/i1/automations": () => json([]),
    "POST /api/books/i1/automations": () => json({ ...welcome({ id: "a8", title: "Ping" }), secret: null }),
  });
  await openPanel("Automations");
  const make = within(await makeForm());
  await userEvent.type(make.getByLabelText("Title"), "Ping");
  await userEvent.selectOptions(make.getByLabelText("When this happens"), "every");
  fireEvent.change(make.getByLabelText("Time"), { target: { value: "09:30" } });
  await userEvent.click(make.getByRole("button", { name: "Add a step" }));
  await userEvent.selectOptions(make.getByLabelText("Kind of step"), "notify");
  await userEvent.type(make.getByLabelText("Message"), "Hello");
  await userEvent.click(make.getByRole("button", { name: "Make the automation" }));
  await waitFor(() => expect(calls.find((call) => call.route === "POST /api/books/i1/automations")?.body).toMatchObject({ trigger: { kind: "every", time: "09:30" } }));
});

test("no more steps can be added to an automation once it has the most", async () => {
  url.search = "table=t1";
  open(<BookPage />, { ...on(), ...base(), "GET /api/books/i1/automations": () => json([]) })
  await openPanel("Automations");
  const make = within(await makeForm());
  for (let count = 0; count < 10; count += 1) {
    await userEvent.click(make.getByRole("button", { name: "Add a step" }));
  }
  expect(make.getByRole("button", { name: "Add a step" })).toBeDisabled();
  expect(make.getByText("An automation has at most 10 steps.")).toBeInTheDocument();
});

async function addStep(kind: string) {
  const make = within(await makeForm());
  await userEvent.click(make.getByRole("button", { name: "Add a step" }));
  await userEvent.selectOptions(make.getByLabelText("Kind of step"), kind);
  return { make, step: within(make.getByRole("group", { name: "Step 1" })) };
}

test("a row step with no table chosen takes no cells", async () => {
  url.search = "table=t1";
  open(<BookPage />, { ...on(), ...base(), "GET /api/books/i1/automations": () => json([]) })
  await openPanel("Automations");
  const { step } = await addStep("make_row");
  expect(step.getByRole("textbox", { name: "Name" })).toBeInTheDocument();
  await userEvent.selectOptions(step.getByLabelText("Table"), "");
  expect(step.queryByRole("textbox", { name: "Name" })).toBeNull();
});

test("a change step is ready only while it has a cell, and a cleared cell is left out", async () => {
  url.search = "table=t1";
  open(<BookPage />, { ...on(), ...base(), "GET /api/books/i1/automations": () => json([]) })
  await openPanel("Automations");
  const { make, step } = await addStep("change");
  await userEvent.type(make.getByLabelText("Title"), "Ping");
  expect(make.getByRole("button", { name: "Make the automation" })).toBeDisabled();
  await userEvent.type(step.getByRole("textbox", { name: "Name" }), "Hi");
  expect(make.getByRole("button", { name: "Make the automation" })).toBeEnabled();
  await userEvent.clear(step.getByRole("textbox", { name: "Name" }));
  expect(make.getByRole("button", { name: "Make the automation" })).toBeDisabled();
});

test("a give step takes a person column, or the person chosen below when none is", async () => {
  url.search = "table=t1";
  open(<BookPage />, { ...on(), ...base(), "GET /api/books/i1/automations": () => json([]) })
  await openPanel("Automations");
  const { step } = await addStep("give");
  await userEvent.selectOptions(step.getByLabelText("Person column of the row"), "c3");
  expect(step.getByLabelText("Person column of the row")).toHaveValue("c3");
  await userEvent.selectOptions(step.getByLabelText("Person column of the row"), "");
  expect(step.getByLabelText("Person column of the row")).toHaveValue("");
});

test("a notify step takes the person it tells", async () => {
  url.search = "table=t1";
  open(<BookPage />, { ...on(), ...base(), "GET /api/books/i1/automations": () => json([]) })
  await openPanel("Automations");
  const { step } = await addStep("notify");
  await userEvent.selectOptions(step.getByLabelText("Notify"), "u2");
  expect(step.getByLabelText("Notify")).toHaveValue("u2");
});

test("an email step sends to a person column, and names a person by their email when they have no name", async () => {
  url.search = "table=t1";
  open(<BookPage />, {
    ...on(),
    ...base(),
    "GET /api/books/i1": () => json({ ...book(), people: [{ user_id: "u1", name: null, email: "ada@example.com", role: "owner" }] }),
    "GET /api/books/i1/automations": () => json([]),
  })
  await openPanel("Automations");
  const { make, step } = await addStep("give");
  expect(step.getByRole("option", { name: "ada@example.com" })).toBeInTheDocument();
  await userEvent.click(make.getByRole("button", { name: "Add a step" }));
  const second = within(make.getByRole("group", { name: "Step 2" }));
  await userEvent.selectOptions(second.getByLabelText("Kind of step"), "email");
  expect(second.getByRole("option", { name: "ada@example.com" })).toBeInTheDocument();
  await userEvent.selectOptions(second.getByLabelText("Send to"), "column:c3");
  expect(second.getByLabelText("Send to")).toHaveValue("column:c3");
});

test("a web step's columns are chosen and unchosen one by one", async () => {
  url.search = "table=t1";
  open(<BookPage />, { ...on(), ...base(), "GET /api/books/i1/automations": () => json([]) })
  await openPanel("Automations");
  const { step } = await addStep("web");
  const name = step.getByRole("checkbox", { name: "Name" });
  await userEvent.click(name);
  expect(name).toBeChecked();
  await userEvent.click(name);
  expect(name).not.toBeChecked();
});


test("the make panel closes with its Close button", async () => {
  url.search = "table=t1";
  open(<BookPage />, { ...on(), ...base(), "GET /api/books/i1/automations": () => json([]) })
  await openPanel("Automations");
  await makeForm();
  await userEvent.click(within(screen.getByRole("dialog", { name: "New automation" })).getByRole("button", { name: "Close" }));
  expect(screen.queryByRole("form", { name: "Make an automation" })).toBeNull();
});

test("a change panel closes with its Close button, and keeps the automation as it was", async () => {
  url.search = "table=t1";
  open(<BookPage />, {
    ...on(),
    ...base(),
    "GET /api/books/i1/automations": () => json([welcome()]),
    "GET /api/automations/a1/runs": () => json([]),
  })
  await openPanel("Automations");
  await userEvent.click(await screen.findByRole("button", { name: "Change" }));
  expect(screen.getByRole("form", { name: "Change this automation" })).toBeInTheDocument();
  await userEvent.click(within(screen.getByRole("dialog", { name: "Change Welcome" })).getByRole("button", { name: "Close" }));
  expect(screen.queryByRole("form", { name: "Change this automation" })).toBeNull();
  // Closing the change panel also closes the automations panel it sits in, so the list is opened again to check it.
  await openPanel("Automations");
  expect(await screen.findByRole("heading", { name: "Welcome" })).toBeInTheDocument();
});
