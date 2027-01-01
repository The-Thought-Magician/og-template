import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, test } from "vitest";
import RecordPage from "@/app/crm/[id]/[row]/page";
import { url } from "./navigation";
import { Boundary, config, json, notFoundDigest, open } from "./server";

const on = (extra: Record<string, unknown> = {}) => json({ ...config, tables: true, crm: true, ...extra });
const crm = (role = "owner") => ({ id: "c1", book_id: "b1", team_id: "t1", title: "Sales", currency: "USD", role, roles: { people: "tp", "people.name": "cn" }, chances: {}, stale_days: 14 });
// The people a record's email can be logged on: every person of the CRM, read from its People table.
const people = { rows: [{ id: "p1", cells: { cn: "Ada" } }, { id: "p2", cells: { cn: "Bo" } }], total: 2, next: null };
const cells = [
  { column_id: "n", title: "Name", kind: "text", meaning: "people.name", value: "Ada" },
  { column_id: "e", title: "Email", kind: "email", meaning: "people.email", value: "ada@example.com" },
  { column_id: "ph", title: "Phone", kind: "phone", meaning: "people.phone", value: "+44 20" },
  { column_id: "co", title: "Company", kind: "link", meaning: "people.company", value: [] },
  { column_id: "x", title: "Notes", kind: "text", meaning: null, value: null },
];
const page = (extra: Record<string, unknown> = {}) => ({ id: "p1", table: "people", name: "Ada", cells, links: [{ id: "c9", name: "Acme", table: "companies" }, { id: "d3", name: "Big deal", table: "deals" }], tasks: [{ id: "t1", text: "Call back", day: "2027-01-03", done: false, row: null, person: null }], ...extra });
const entries = [
  { id: "e1", kind: "note", text: "Spoke about price", days: null, at: "2027-01-02T10:00:00Z", by: "Ada", mine: true, row: { id: "p1", name: "Ada" }, meeting: null },
  { id: "e2", kind: "stage", text: "Moved to Offer", days: 12, at: "2027-01-03T10:00:00Z", by: "Team member", mine: false, row: { id: "d3", name: "Big deal" }, meeting: null },
];
const saved = { ...entries[0], text: "Spoke about the price" };

function routes(extra: Record<string, unknown> = {}, role = "owner") {
  return {
    "GET /api/config": () => on(),
    "GET /api/crm/c1": () => json(crm(role)),
    "GET /api/crm/c1/rows/p1": () => json(page()),
    "GET /api/crm/c1/rows/p1/timeline": () => json(entries),
    "POST /api/tables/tp/query": () => json(people),
    ...extra,
  };
}

beforeEach(() => {
  url.id = "c1";
  url.row = "p1";
});

describe("the record", () => {
  test("it is not there while the CRM is off", async () => {
    open(
      <Boundary>
        <RecordPage />
      </Boundary>,
      { "GET /api/config": () => on({ crm: false }) },
    );
    expect(await screen.findByText(notFoundDigest)).toBeInTheDocument();
  });

  test("a row that is not in this CRM is not found", async () => {
    open(
      <Boundary>
        <RecordPage />
      </Boundary>,
      routes({ "GET /api/crm/c1/rows/p1": () => json({ detail: "Pick a person, company or deal of this CRM." }, 422) }),
    );
    expect(await screen.findByText(notFoundDigest)).toBeInTheDocument();
  });

  test("a CRM that is not there is not found, and one that cannot be read says why", async () => {
    url.id = "c9";
    open(
      <Boundary>
        <RecordPage />
      </Boundary>,
      routes({ "GET /api/crm/c9": () => json({ detail: "Not found." }, 404) }),
    );
    expect(await screen.findByText(notFoundDigest)).toBeInTheDocument();
  });

  test("a CRM that cannot be read says why", async () => {
    open(<RecordPage />, routes({ "GET /api/crm/c1": () => json({ detail: "Something went wrong. Try again." }, 500) }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Something went wrong.");
  });

  test("a failure to read the row is said", async () => {
    open(<RecordPage />, routes({ "GET /api/crm/c1/rows/p1": () => json({ detail: "Something went wrong. Try again." }, 500) }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Something went wrong.");
  });

  test("the heading is the name, with a link back to the section of its table", async () => {
    open(<RecordPage />, routes());
    expect(await screen.findByRole("heading", { name: "Ada" })).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Back to the CRM" })).toHaveAttribute("href", "/crm/c1?show=people");
  });

  test("a record with no name says Untitled", async () => {
    open(<RecordPage />, routes({ "GET /api/crm/c1/rows/p1": () => json(page({ name: "", table: "deals" })) }));
    expect(await screen.findByRole("heading", { name: "Untitled" })).toBeInTheDocument();
  });
});

describe("the details", () => {
  test("an email and a phone are links, an empty field says so, and a link cell is left out", async () => {
    open(<RecordPage />, routes());
    expect(await screen.findByRole("link", { name: "ada@example.com" })).toHaveAttribute("href", "mailto:ada@example.com");
    expect(screen.getByRole("link", { name: "+44 20" })).toHaveAttribute("href", "tel:+4420");
    expect(screen.getByText("Empty")).toBeInTheDocument();
    expect(within(screen.getByRole("heading", { name: "Details" }).parentElement!).queryByText("Company")).toBeNull();
  });
});

describe("the timeline", () => {
  test("lines are listed with their words, and a line from another record links to it", async () => {
    open(<RecordPage />, routes());
    expect(await screen.findByText("Spoke about price")).toBeInTheDocument();
    expect(screen.getByText("Moved to Offer")).toBeInTheDocument();
    expect(screen.getByText("after 12 days in the last stage")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "On Big deal" })).toHaveAttribute("href", "/crm/c1/d3");
  });

  test("the lines of a note keep their line breaks", async () => {
    open(<RecordPage />, routes({ "GET /api/crm/c1/rows/p1/timeline": () => json([{ ...entries[0], text: "First line\nSecond line" }]) }));
    expect(await screen.findByText(/First line/)).toHaveClass("whitespace-pre-line");
  });

  test("an empty timeline says so, and a failed one is said", async () => {
    open(<RecordPage />, routes({ "GET /api/crm/c1/rows/p1/timeline": () => json([]) }));
    expect(await screen.findByText("Nothing is written on this yet.")).toBeInTheDocument();
  });

  test("a timeline that cannot be read says why", async () => {
    open(<RecordPage />, routes({ "GET /api/crm/c1/rows/p1/timeline": () => json({ detail: "Timeline is not there." }, 404) }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Timeline is not there.");
  });

  test("a written line is changed, with its words and its time", async () => {
    const user = userEvent.setup();
    const calls = open(<RecordPage />, routes({ "POST /api/crm/c1/entries/e1": () => json(saved) }));
    await user.click(await screen.findByRole("button", { name: "Change the line from Ada" }));
    const form = screen.getByRole("form", { name: "Change the line" });
    const words = within(form).getByRole("textbox", { name: "What happened" });
    await user.clear(words);
    await user.type(words, "Spoke about the price");
    await user.click(within(form).getByRole("button", { name: "Save the line" }));
    expect(await screen.findByRole("status")).toHaveTextContent("Saved the line.");
    const body = calls.find((call) => call.route === "POST /api/crm/c1/entries/e1")?.body as { text: string; when: string };
    expect(body.text).toBe("Spoke about the price");
    expect(body.when).toMatch(/^2027-01-02T/);
  });

  test("a change that fails keeps the form and says why", async () => {
    const user = userEvent.setup();
    open(<RecordPage />, routes({ "POST /api/crm/c1/entries/e1": () => json({ detail: "Changed meanwhile." }, 409) }));
    await user.click(await screen.findByRole("button", { name: "Change the line from Ada" }));
    await user.click(screen.getByRole("button", { name: "Save the line" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Changed meanwhile.");
    expect(screen.getByRole("form", { name: "Change the line" })).toBeInTheDocument();
  });

  test("a change can be dropped, and the line stays as it was", async () => {
    const user = userEvent.setup();
    open(<RecordPage />, routes());
    await user.click(await screen.findByRole("button", { name: "Change the line from Ada" }));
    await user.click(screen.getByRole("button", { name: "Keep it as it was" }));
    expect(screen.queryByRole("form", { name: "Change the line" })).toBeNull();
    expect(screen.getByText("Spoke about price")).toBeInTheDocument();
  });

  test("the time of a line can be changed", async () => {
    const user = userEvent.setup();
    open(<RecordPage />, routes());
    await user.click(await screen.findByRole("button", { name: "Change the line from Ada" }));
    const when = within(screen.getByRole("form", { name: "Change the line" })).getByLabelText("When");
    fireEvent.change(when, { target: { value: "2027-01-05T09:30" } });
    expect(when).toHaveValue("2027-01-05T09:30");
  });

  test("a written line is removed after a question", async () => {
    const user = userEvent.setup();
    const calls = open(<RecordPage />, routes({ "DELETE /api/crm/c1/entries/e1": () => new Response(null, { status: 204 }) }));
    await user.click(await screen.findByRole("button", { name: "Remove the line from Ada" }));
    await user.click(screen.getByRole("button", { name: "Remove the line" }));
    expect(await screen.findByRole("status")).toHaveTextContent("Removed the line.");
    expect(calls.some((call) => call.route === "DELETE /api/crm/c1/entries/e1")).toBe(true);
  });

  test("a removed line leaves the timeline, and focus goes to the Timeline heading", async () => {
    const user = userEvent.setup();
    open(<RecordPage />, routes({ "DELETE /api/crm/c1/entries/e1": () => new Response(null, { status: 204 }), "GET /api/crm/c1/rows/p1/timeline": [() => json(entries), () => json(entries.slice(1))] }));
    await user.click(await screen.findByRole("button", { name: "Remove the line from Ada" }));
    await user.click(screen.getByRole("button", { name: "Remove the line" }));
    await waitFor(() => expect(screen.getByRole("heading", { name: "Timeline" })).toHaveFocus());
    expect(screen.queryByText("Spoke about price")).toBeNull();
  });

  test("a line that cannot be removed says why, and keeps the focus where it was", async () => {
    const user = userEvent.setup();
    open(<RecordPage />, routes({ "DELETE /api/crm/c1/entries/e1": () => json({ detail: "Not yours to remove." }, 403) }));
    await user.click(await screen.findByRole("button", { name: "Remove the line from Ada" }));
    await user.click(screen.getByRole("button", { name: "Remove the line" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Not yours to remove.");
    expect(screen.getByRole("heading", { name: "Timeline" })).not.toHaveFocus();
  });

  test("a saved change gives the focus back to its Change button", async () => {
    const user = userEvent.setup();
    open(<RecordPage />, routes({ "POST /api/crm/c1/entries/e1": () => json(saved) }));
    await user.click(await screen.findByRole("button", { name: "Change the line from Ada" }));
    await user.click(screen.getByRole("button", { name: "Save the line" }));
    await waitFor(() => expect(screen.getByRole("button", { name: "Change the line from Ada" })).toHaveFocus());
  });

  test("Keep it as it was gives the focus back to the Change button of the line", async () => {
    const user = userEvent.setup();
    open(<RecordPage />, routes());
    await user.click(await screen.findByRole("button", { name: "Change the line from Ada" }));
    await user.click(screen.getByRole("button", { name: "Keep it as it was" }));
    expect(screen.getByRole("button", { name: "Change the line from Ada" })).toHaveFocus();
  });

  test("a stage line has no change and no removal", async () => {
    open(<RecordPage />, routes());
    await screen.findByText("Spoke about price");
    expect(screen.queryByRole("button", { name: /from Team member/ })).toBeNull();
  });

  test("a member changes and removes only the lines they wrote", async () => {
    const theirs = { id: "e3", kind: "call", text: "Rang Bo", days: null, at: "2027-01-04T10:00:00Z", by: "Bo", mine: false, row: { id: "p1", name: "Ada" }, meeting: null };
    open(<RecordPage />, routes({ "GET /api/crm/c1/rows/p1/timeline": () => json([...entries.slice(0, 1), theirs]) }, "member"));
    await screen.findByText("Rang Bo");
    expect(screen.getByRole("button", { name: "Change the line from Ada" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Remove the line from Ada" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Change the line from Bo" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Remove the line from Bo" })).toBeNull();
  });

  test("an owner changes the lines of others too", async () => {
    const theirs = { id: "e3", kind: "call", text: "Rang Bo", days: null, at: "2027-01-04T10:00:00Z", by: "Bo", mine: false, row: { id: "p1", name: "Ada" }, meeting: null };
    open(<RecordPage />, routes({ "GET /api/crm/c1/rows/p1/timeline": () => json([theirs]) }));
    expect(await screen.findByRole("button", { name: "Change the line from Bo" })).toBeInTheDocument();
  });

  test("a viewer reads the timeline and sees no control to change it", async () => {
    open(<RecordPage />, routes({}, "viewer"));
    await screen.findByText("Spoke about price");
    expect(screen.queryByRole("button", { name: "Change the line from Ada" })).toBeNull();
    expect(screen.queryByRole("form", { name: "Write a note" })).toBeNull();
  });
});

describe("writing a note", () => {
  test("a note is written with its words and its time", async () => {
    const user = userEvent.setup();
    const calls = open(<RecordPage />, routes({ "POST /api/crm/c1/rows/p1/entries": () => json(entries[0], 201) }));
    const form = await screen.findByRole("form", { name: "Write a note" });
    await user.type(within(form).getByRole("textbox", { name: "What happened" }), "Called, she is keen");
    await user.click(within(form).getByRole("button", { name: "Write it on the timeline" }));
    expect(await screen.findByRole("status")).toHaveTextContent("Wrote it on the timeline.");
    const body = calls.find((call) => call.route === "POST /api/crm/c1/rows/p1/entries")?.body as { kind: string; text: string; when: string };
    expect(body).toEqual(expect.objectContaining({ kind: "note", text: "Called, she is keen" }));
    expect(body.when).toMatch(/Z$/);
    expect(within(form).getByRole("textbox", { name: "What happened" })).toHaveValue("");
  });

  test("the time of a note can be set", async () => {
    open(<RecordPage />, routes());
    const form = await screen.findByRole("form", { name: "Write a note" });
    const when = within(form).getByLabelText("When");
    fireEvent.change(when, { target: { value: "2027-01-05T09:30" } });
    expect(when).toHaveValue("2027-01-05T09:30");
  });

  test("a failed note keeps its words and says why", async () => {
    const user = userEvent.setup();
    open(<RecordPage />, routes({ "POST /api/crm/c1/rows/p1/entries": () => json({ detail: "Write what happened." }, 422) }));
    const form = await screen.findByRole("form", { name: "Write a note" });
    await user.type(within(form).getByRole("textbox", { name: "What happened" }), "Call");
    await user.selectOptions(within(form).getByRole("combobox", { name: "Kind" }), "call");
    await user.click(within(form).getByRole("button", { name: "Write it on the timeline" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Write what happened.");
    expect(within(form).getByRole("textbox", { name: "What happened" })).toHaveValue("Call");
  });

  test("a meeting is written on the record when it is shared with this team", async () => {
    const user = userEvent.setup();
    const calls = open(
      <RecordPage />,
      routes({
        "GET /api/config": () => on({ meetings: true }),
        "GET /api/meetings": () =>
          json({
            meetings: [
              { id: "m1", title: "Kickoff", mine: true, team_id: "t1" },
              { id: "m2", title: "Private", mine: true, team_id: null },
            ],
            missing: [],
          }),
        "POST /api/crm/c1/rows/p1/entries": () => json({ ...entries[0], kind: "meeting" }, 201),
      }),
    );
    const form = await screen.findByRole("form", { name: "Write a note" });
    await user.selectOptions(within(form).getByRole("combobox", { name: "Kind" }), "meeting");
    expect(within(form).queryByRole("option", { name: "Private" })).toBeNull();
    await user.selectOptions(within(form).getByRole("combobox", { name: "Meeting shared with this team" }), "m1");
    await user.click(within(form).getByRole("button", { name: "Write it on the timeline" }));
    await waitFor(() => expect(calls.some((call) => call.route === "POST /api/crm/c1/rows/p1/entries")).toBe(true));
    expect(calls.find((call) => call.route === "POST /api/crm/c1/rows/p1/entries")?.body).toEqual(expect.objectContaining({ kind: "meeting", meeting: "m1" }));
  });

  test("with no meeting shared, the choice says so", async () => {
    const user = userEvent.setup();
    open(<RecordPage />, routes({ "GET /api/config": () => on({ meetings: true }), "GET /api/meetings": () => json({ meetings: [], missing: [] }) }));
    const form = await screen.findByRole("form", { name: "Write a note" });
    await user.selectOptions(within(form).getByRole("combobox", { name: "Kind" }), "meeting");
    expect(within(form).getByText("No meeting is shared with this team yet.")).toBeInTheDocument();
  });

  test("a meetings list that cannot be read is said", async () => {
    open(<RecordPage />, routes({ "GET /api/config": () => on({ meetings: true }), "GET /api/meetings": () => json({ detail: "Meetings are off." }, 409) }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Meetings are off.");
  });

  test("with meetings off, there is no meeting choice", async () => {
    open(<RecordPage />, routes());
    const form = await screen.findByRole("form", { name: "Write a note" });
    expect(within(form).queryByRole("option", { name: "Meeting" })).toBeNull();
  });
});

describe("tasks and links", () => {
  test("a task of the record is ticked off", async () => {
    const user = userEvent.setup();
    const calls = open(<RecordPage />, routes({ "POST /api/crm-tasks/t1": () => new Response(null, { status: 204 }) }));
    await user.click(await screen.findByRole("checkbox", { name: "Done: Call back" }));
    expect(await screen.findByRole("status")).toHaveTextContent("Ticked off the task.");
    expect(calls.find((call) => call.route === "POST /api/crm-tasks/t1")?.body).toEqual({ done: true });
  });

  test("the words of a task open it in a panel, with its tick beside them", async () => {
    const user = userEvent.setup();
    open(<RecordPage />, routes());
    expect(await screen.findByRole("checkbox", { name: "Done: Call back" })).toBeInTheDocument();
    await user.click(await screen.findByRole("button", { name: "Change Call back" }));
    const panel = screen.getByRole("dialog", { name: "Change the task" });
    expect(within(panel).getByRole("textbox", { name: "What to do" })).toHaveValue("Call back");
  });

  test("a task is removed, and focus goes to the Tasks heading", async () => {
    const user = userEvent.setup();
    open(<RecordPage />, routes({ "DELETE /api/crm-tasks/t1": () => new Response(null, { status: 204 }) }));
    await user.click(await screen.findByRole("button", { name: "Change Call back" }));
    await user.click(screen.getByRole("button", { name: "Remove Call back" }));
    await user.click(screen.getByRole("button", { name: "Remove the task" }));
    await waitFor(() => expect(screen.getByRole("heading", { name: "Tasks" })).toHaveFocus());
  });

  test("a task added here is about this record", async () => {
    const user = userEvent.setup();
    const calls = open(<RecordPage />, routes({ "POST /api/crm/c1/tasks": () => json({ id: "t2", text: "Send the quote", day: "2027-01-04", done: false, row: null, person: null }, 201) }));
    await user.click(await screen.findByRole("button", { name: "New task" }));
    const form = screen.getByRole("form", { name: "Add a task" });
    await user.type(within(form).getByRole("textbox", { name: "What to do" }), "Send the quote");
    await user.click(within(form).getByRole("button", { name: "Add the task" }));
    await waitFor(() => expect(calls.some((call) => call.route === "POST /api/crm/c1/tasks")).toBe(true));
    expect(calls.find((call) => call.route === "POST /api/crm/c1/tasks")?.body).toEqual(expect.objectContaining({ row: "p1" }));
  });

  test("a link with no name is shown as Untitled", async () => {
    open(<RecordPage />, routes({ "GET /api/crm/c1/rows/p1": () => json(page({ links: [{ id: "c8", name: "", table: "companies" }] })) }));
    expect(await screen.findByRole("link", { name: "Untitled" })).toHaveAttribute("href", "/crm/c1/c8");
  });

  test("the links of the record lead to each record, with what they are", async () => {
    open(<RecordPage />, routes());
    expect(await screen.findByRole("link", { name: "Acme" })).toHaveAttribute("href", "/crm/c1/c9");
    expect(screen.getByRole("link", { name: "Big deal" })).toHaveAttribute("href", "/crm/c1/d3");
    expect(screen.getByText("Deal")).toBeInTheDocument();
  });

  test("empty tasks and links say so", async () => {
    open(<RecordPage />, routes({ "GET /api/crm/c1/rows/p1": () => json(page({ tasks: [], links: [] })) }));
    expect(await screen.findByText("No open tasks for this.")).toBeInTheDocument();
    expect(screen.getByText("Nothing is linked to this yet.")).toBeInTheDocument();
  });

  test("a viewer sees no task form and no tick", async () => {
    open(<RecordPage />, routes({}, "viewer"));
    expect(await screen.findByText("Call back")).toBeInTheDocument();
    expect(screen.queryByRole("form", { name: "Add a task" })).toBeNull();
    expect(screen.queryByRole("checkbox", { name: "Done: Call back" })).toBeNull();
  });
});

describe("the panel of a new task", () => {
  test("New task closes with Close, and nothing is sent", async () => {
    const user = userEvent.setup();
    const calls = open(<RecordPage />, routes({ "POST /api/crm/c1/tasks": () => json({ id: "t2", text: "Send the quote", day: "2027-01-04", done: false, row: null, person: null }, 201) }));
    await user.click(await screen.findByRole("button", { name: "New task" }));
    await user.click(screen.getByRole("button", { name: "Close" }));
    expect(screen.queryByRole("form", { name: "Add a task" })).toBeNull();
    expect(calls.some((call) => call.route === "POST /api/crm/c1/tasks")).toBe(false);
  });
});
