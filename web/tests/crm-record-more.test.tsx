import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, test } from "vitest";
import RecordPage from "@/app/crm/[id]/[row]/page";
import { url } from "./navigation";
import { config, json, open } from "./server";

const on = (extra: Record<string, unknown> = {}) => json({ ...config, tables: true, crm: true, ...extra });
const crm = { id: "c1", book_id: "b1", team_id: "t1", title: "Sales", currency: "USD", role: "owner", roles: { people: "tp", "people.name": "cn" }, chances: {}, stale_days: 14 };
const people = { rows: [{ id: "p1", cells: { cn: "Ada" } }, { id: "p2", cells: { cn: "Bo" } }], total: 2, next: null };
const person = { id: "p1", table: "people", name: "Ada", cells: [], links: [], tasks: [] };
const company = {
  id: "c9",
  table: "companies",
  name: "Acme",
  cells: [],
  links: [
    { id: "p2", name: "Bo", table: "people" },
    { id: "d3", name: "Big deal", table: "deals" },
  ],
  tasks: [],
};
beforeEach(() => {
  url.id = "c1";
  url.row = "p1";
});

const answer = (extra: Record<string, unknown> = {}) => ({ summary: "Ada asked about the price.", ...extra });

// Opens the "Log an email" form as a person does, and returns it.
async function logForm() {
  await userEvent.click(await screen.findByRole("button", { name: "Log an email" }));
  return screen.findByRole("form", { name: "Log an email" });
}

function routes(extra: Record<string, unknown> = {}) {
  return {
    "GET /api/config": () => on({ ai: true }),
    "GET /api/crm/c1": () => json(crm),
    "GET /api/crm/c1/rows/p1": () => json(person),
    "GET /api/crm/c1/rows/p1/timeline": () => json([]),
    "GET /api/crm/c1/rows/c9": () => json(company),
    "GET /api/crm/c1/rows/c9/timeline": () => json([]),
    "POST /api/tables/tp/query": () => json(people),
    ...extra,
  };
}

describe("the briefing", () => {
  test("the AI answers what to know before the call", async () => {
    const user = userEvent.setup();
    const calls = open(<RecordPage />, routes({ "POST /api/crm/c1/rows/p1/briefing": () => json(answer()) }));
    await user.click(await screen.findByRole("button", { name: "What should I know before the call?" }));
    expect(await screen.findByText("Ada asked about the price.")).toBeInTheDocument();
    expect(calls.some((call) => call.route === "POST /api/crm/c1/rows/p1/briefing")).toBe(true);
  });

  test("when the owner has not let the AI read rows, it says where to turn that on", async () => {
    const user = userEvent.setup();
    open(<RecordPage />, routes({ "POST /api/crm/c1/rows/p1/briefing": () => json({ detail: "The team's owner has not let the AI read its rows." }, 403) }));
    await user.click(await screen.findByRole("button", { name: "What should I know before the call?" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("The team's owner has not let the AI read its rows.");
    expect(screen.getByRole("link", { name: "the team's page" })).toHaveAttribute("href", "/teams/t1");
  });

  test("any other failure is said as the server says it", async () => {
    const user = userEvent.setup();
    open(<RecordPage />, routes({ "POST /api/crm/c1/rows/p1/briefing": () => json({ detail: "Today's AI requests are used up." }, 429) }));
    await user.click(await screen.findByRole("button", { name: "What should I know before the call?" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Today's AI requests are used up.");
    expect(screen.queryByRole("link", { name: "the team's page" })).toBeNull();
  });

  test("with AI off there is no briefing", async () => {
    open(<RecordPage />, routes({ "GET /api/config": () => on({ ai: false }) }));
    await screen.findByRole("form", { name: "Write a note" });
    expect(screen.queryByRole("button", { name: "What should I know before the call?" })).toBeNull();
  });
});

describe("logging an email", () => {
  test("the form is closed at first, opens in a wide panel from its button with the paste box focused, and closes back to the button", async () => {
    const user = userEvent.setup();
    open(<RecordPage />, routes());
    const button = await screen.findByRole("button", { name: "Log an email" });
    expect(screen.queryByRole("form", { name: "Log an email" })).toBeNull();
    await user.click(button);
    const form = await screen.findByRole("form", { name: "Log an email" });
    expect(within(form).getByRole("textbox", { name: "Paste the email" })).toHaveFocus();
    expect(screen.getByRole("dialog", { name: "Log an email" })).toBeInTheDocument();
    await user.click(within(form).getByRole("button", { name: "Close" }));
    expect(screen.queryByRole("form", { name: "Log an email" })).toBeNull();
    expect(screen.getByRole("button", { name: "Log an email" })).toHaveFocus();
  });

  test("the panel's own Close shuts the form and gives the focus back to its button", async () => {
    const user = userEvent.setup();
    open(<RecordPage />, routes());
    await user.click(await screen.findByRole("button", { name: "Log an email" }));
    const dialog = await screen.findByRole("dialog", { name: "Log an email" });
    await user.click(within(dialog).getAllByRole("button", { name: "Close" })[0]);
    expect(screen.queryByRole("form", { name: "Log an email" })).toBeNull();
    expect(screen.getByRole("button", { name: "Log an email" })).toHaveFocus();
  });

  test("the timeline follows Write a note when the email form is closed", async () => {
    open(<RecordPage />, routes());
    const note = await screen.findByRole("form", { name: "Write a note" });
    const log = screen.getByRole("button", { name: "Log an email" });
    const timeline = screen.getByRole("heading", { name: "Timeline" });
    expect(note.compareDocumentPosition(log) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    // Log an email sits in the head row of the timeline, so it comes after the heading.
    expect(timeline.compareDocumentPosition(log) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  });

  test("a person's own record ticks that person, and a pasted email goes to them", async () => {
    const user = userEvent.setup();
    const calls = open(<RecordPage />, routes({ "POST /api/crm/c1/emails": () => json({ people: [{ id: "p1", name: "Ada" }] }, 201) }));
    const form = await logForm();
    expect(await within(form).findByRole("checkbox", { name: "Ada" })).toBeChecked();
    await user.type(within(form).getByRole("textbox", { name: "Paste the email" }), "Subject\n\nHello");
    await user.click(within(form).getByRole("button", { name: "Log the email" }));
    expect(await screen.findByText("Logged on Ada.")).toBeInTheDocument();
    expect(calls.find((call) => call.route === "POST /api/crm/c1/emails")?.body).toEqual({ text: "Subject\n\nHello", rows: ["p1"] });
  });

  test("on a company, its people are ticked by hand, and with none ticked the email goes without them", async () => {
    const user = userEvent.setup();
    const calls = open(<RecordPage />, routes({ "POST /api/crm/c1/emails": () => json({ people: [{ id: "p2", name: "Bo" }] }, 201) }));
    url.row = "c9";
    const form = await logForm();
    const bo = await within(form).findByRole("checkbox", { name: "Bo" });
    expect(bo).not.toBeChecked();
    await user.type(within(form).getByRole("textbox", { name: "Paste the email" }), "Hi");
    await user.click(within(form).getByRole("button", { name: "Log the email" }));
    await waitFor(() => expect(calls.some((call) => call.route === "POST /api/crm/c1/emails")).toBe(true));
    expect(calls.find((call) => call.route === "POST /api/crm/c1/emails")?.body).toEqual({ text: "Hi", rows: undefined });
    await user.click(bo);
    expect(bo).toBeChecked();
    await user.click(bo);
    expect(bo).not.toBeChecked();
  });

  test("a company with no people linked still lists every person of the CRM to tick", async () => {
    url.row = "c9";
    open(<RecordPage />, routes({ "GET /api/crm/c1/rows/c9": () => json({ ...company, links: [] }) }));
    const form = await logForm();
    expect(await within(form).findByRole("checkbox", { name: "Ada" })).not.toBeChecked();
    expect(within(form).getByRole("checkbox", { name: "Bo" })).not.toBeChecked();
  });

  test("a People table that cannot be read is said, and the email can still be pasted", async () => {
    open(<RecordPage />, routes({ "POST /api/tables/tp/query": () => json({ detail: "The people cannot be read." }, 500) }));
    const form = await logForm();
    expect(await within(form).findByRole("alert")).toHaveTextContent("The people cannot be read.");
    expect(within(form).getByRole("textbox", { name: "Paste the email" })).toBeEnabled();
  });

  test("a person with no name is listed as Untitled", async () => {
    open(<RecordPage />, routes({ "POST /api/tables/tp/query": () => json({ rows: [{ id: "p3", cells: { cn: null } }], total: 1, next: null }) }));
    const form = await logForm();
    expect(await within(form).findByRole("checkbox", { name: "Untitled" })).not.toBeChecked();
  });

  test("a CRM with more people than the list holds says that only the first are listed", async () => {
    open(<RecordPage />, routes({ "POST /api/tables/tp/query": () => json({ rows: people.rows, total: 300, next: { sort: [], position: 0, id: "x" } }) }));
    const form = await logForm();
    expect(await within(form).findByText("Only the first 200 people are listed.")).toBeInTheDocument();
  });

  test("a search box finds the people past the first 200, and an empty search lists everybody again", async () => {
    const user = userEvent.setup();
    const big = { rows: people.rows, total: 300, next: { sort: [], position: 0, id: "x" } };
    const bo = { rows: [{ id: "p2", cells: { cn: "Bo" } }], total: 1, next: null };
    const calls = open(<RecordPage />, routes({ "POST /api/tables/tp/query": [() => json(big), () => json(bo), () => json(big)] }));
    const form = await logForm();
    await within(form).findByText("Only the first 200 people are listed.");
    const search = within(form).getByRole("searchbox", { name: "Find a person" });
    await user.type(search, "Bo");
    await user.click(within(form).getByRole("button", { name: "Find" }));
    expect(await within(form).findByRole("checkbox", { name: "Bo" })).toBeInTheDocument();
    expect(within(form).queryByRole("checkbox", { name: "Ada" })).toBeNull();
    expect(within(form).queryByText(/Only the first 200/)).toBeNull();
    await user.clear(search);
    await user.click(within(form).getByRole("button", { name: "Find" }));
    expect(await within(form).findByRole("checkbox", { name: "Ada" })).toBeInTheDocument();
    const queries = calls.filter((call) => call.route === "POST /api/tables/tp/query").map((call) => (call.body as { search?: string }).search);
    expect(queries).toEqual([undefined, "Bo", undefined]);
  });

  test("Enter in the search box finds people and does not send the email", async () => {
    const user = userEvent.setup();
    const big = { rows: people.rows, total: 300, next: { sort: [], position: 0, id: "x" } };
    const calls = open(<RecordPage />, routes({ "POST /api/tables/tp/query": [() => json(big), () => json({ rows: [], total: 0, next: null })] }));
    const form = await logForm();
    const search = await within(form).findByRole("searchbox", { name: "Find a person" });
    await user.type(search, "Zz{Enter}");
    expect(await within(form).findByText('No person matches "Zz".')).toBeInTheDocument();
    expect(calls.some((call) => call.route === "POST /api/crm/c1/emails")).toBe(false);
  });

  test("a failed search is said, and the ticks already made stay", async () => {
    const user = userEvent.setup();
    const big = { rows: people.rows, total: 300, next: { sort: [], position: 0, id: "x" } };
    open(<RecordPage />, routes({ "POST /api/tables/tp/query": [() => json(big), () => json({ detail: "Search is down." }, 500)] }));
    const form = await logForm();
    await user.click(await within(form).findByRole("checkbox", { name: "Bo" }));
    await user.type(within(form).getByRole("searchbox", { name: "Find a person" }), "Bo");
    await user.click(within(form).getByRole("button", { name: "Find" }));
    expect(await within(form).findByRole("alert")).toHaveTextContent("Search is down.");
    expect(within(form).getByRole("checkbox", { name: "Bo" })).toBeChecked();
  });

  test("a search that finds more than 200 says so", async () => {
    const user = userEvent.setup();
    const big = { rows: people.rows, total: 300, next: { sort: [], position: 0, id: "x" } };
    open(<RecordPage />, routes({ "POST /api/tables/tp/query": [() => json(big), () => json(big)] }));
    const form = await logForm();
    await within(form).findByText("Only the first 200 people are listed.");
    await user.type(within(form).getByRole("searchbox", { name: "Find a person" }), "A");
    await user.click(within(form).getByRole("button", { name: "Find" }));
    expect(await within(form).findByText("Only the first 200 matches are listed.")).toBeInTheDocument();
  });

  test("a CRM of 200 people or fewer has no search box", async () => {
    open(<RecordPage />, routes());
    const form = await logForm();
    await within(form).findByRole("checkbox", { name: "Ada" });
    expect(within(form).queryByRole("searchbox", { name: "Find a person" })).toBeNull();
  });

  test("an .eml file is sent as it is, and the text is set aside", async () => {
    const user = userEvent.setup();
    const calls = open(<RecordPage />, routes({ "POST /api/crm/c1/emails/eml": () => json({ people: [] }, 201) }));
    const form = await logForm();
    const text = within(form).getByRole("textbox", { name: "Paste the email" });
    await user.type(text, "Hi");
    await user.upload(within(form).getByLabelText("Or pick an .eml file"), new File(["From: ada@example.com"], "mail.eml", { type: "message/rfc822" }));
    expect(text).toBeDisabled();
    await user.click(within(form).getByRole("button", { name: "Log the email" }));
    expect(await screen.findByText("Logged on no one.")).toBeInTheDocument();
    const sent = calls.find((call) => call.route === "POST /api/crm/c1/emails/eml")?.body as Blob;
    expect(sent.type).toBe("message/rfc822");
    expect(text).toHaveValue("");
  });

  test("the file choice has the frame of the CSV import", async () => {
    open(<RecordPage />, routes());
    const form = await logForm();
    expect(within(form).getByLabelText("Or pick an .eml file")).toHaveClass("input", "py-2");
  });

  test("a file choice that is cancelled leaves the paste box open", async () => {
    open(<RecordPage />, routes());
    const form = await logForm();
    const input = within(form).getByLabelText("Or pick an .eml file");
    let chosen: File[] = [new File(["x"], "mail.eml")];
    Object.defineProperty(input, "files", { configurable: true, get: () => chosen });
    fireEvent.change(input, { target: {} });
    expect(within(form).getByRole("textbox", { name: "Paste the email" })).toBeDisabled();
    chosen = [];
    fireEvent.change(input, { target: {} });
    expect(within(form).getByRole("textbox", { name: "Paste the email" })).toBeEnabled();
  });

  test("an email the CRM cannot use is said, and the text is kept", async () => {
    const user = userEvent.setup();
    open(<RecordPage />, routes({ "POST /api/crm/c1/emails": () => json({ detail: "No person in this CRM has an address in this email." }, 422) }));
    const form = await logForm();
    const text = within(form).getByRole("textbox", { name: "Paste the email" });
    await user.type(text, "Hi");
    await user.click(within(form).getByRole("button", { name: "Log the email" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("No person in this CRM has an address in this email.");
    expect(text).toHaveValue("Hi");
  });

  test("a viewer has no email log", async () => {
    open(<RecordPage />, routes({ "GET /api/crm/c1": () => json({ ...crm, role: "viewer" }) }));
    await screen.findByRole("heading", { name: "Ada" });
    expect(screen.queryByRole("form", { name: "Log an email" })).toBeNull();
  });
});
