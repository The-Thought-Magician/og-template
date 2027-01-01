import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, test } from "vitest";
import CrmPage from "@/app/crm/[id]/page";
import { url } from "./navigation";
import { config, json, open } from "./server";

const on = (ai = true) => json({ ...config, tables: true, crm: true, ai });
const crm = (role = "owner") => ({ id: "c1", book_id: "b1", team_id: "t1", title: "Sales", currency: "USD", role, roles: { people: "t3", "people.name": "n", "people.email": "e", "people.phone": "p", "people.company": "co", companies: "t4", "companies.name": "cn", "companies.site": "cs" }, chances: {}, stale_days: 14 });
const proposal = {
  people: [
    { name: "Ada", email: "ada@example.com", phone: null, company: "Acme" },
    { name: "Bo", email: null, phone: null, company: null },
  ],
  company: { name: "Acme", site: "acme.example" },
  task: { text: "Send the quote", day: "2027-02-01" },
  stage: "Talking",
};

const routes = (extra: Record<string, unknown> = {}, role = "owner") => ({
  "GET /api/config": () => on(),
  "GET /api/crm/c1": () => json(crm(role)),
  "GET /api/crm/c1/tasks?everyone=false": () => json({ late: [], today: [], next: [] }),
  ...extra,
});

beforeEach(() => {
  url.id = "c1";
  url.search = "";
});

const note = () => within(screen.getByRole("dialog", { name: "Read a note" }));

// The reader is a panel that a person opens from the Tasks tab.
async function readTheNote(user: ReturnType<typeof userEvent.setup>) {
  await user.click(await screen.findByRole("button", { name: "Read a note" }));
  const box = await screen.findByRole("textbox", { name: "Paste a signature, an email or a note" });
  await user.type(box, "Ada Lovelace, ada@example.com, Acme");
  await user.click(screen.getByRole("button", { name: "Read the note" }));
  return screen.findByRole("button", { name: "Save the ticked lines" });
}

describe("reading a note", () => {
  test("the note is proposed as ticked lines that can be changed", async () => {
    const user = userEvent.setup();
    open(<CrmPage />, routes({ "POST /api/crm/c1/suggest": () => json(proposal) }));
    await readTheNote(user);
    const people = screen.getAllByRole("checkbox", { name: "Save this person" });
    expect(people).toHaveLength(2);
    expect(people.every((box) => (box as HTMLInputElement).checked)).toBe(true);
    expect(note().getAllByRole("textbox", { name: "Email" })[0]).toHaveValue("ada@example.com");
    expect(note().getByRole("textbox", { name: "Site" })).toHaveValue("acme.example");
    expect(note().getByRole("textbox", { name: "What to do" })).toHaveValue("Send the quote");
    expect(note().getByText(/The note names the stage Talking/)).toBeInTheDocument();
  });

  test("a note with no company, no task and no stage shows only its people", async () => {
    const user = userEvent.setup();
    open(<CrmPage />, routes({ "POST /api/crm/c1/suggest": () => json({ people: [{ name: "Bo", email: null, phone: null, company: null }], company: null, task: null, stage: null }) }));
    await readTheNote(user);
    expect(screen.queryByRole("group", { name: "Company" })).toBeNull();
    expect(note().queryByText(/The note names the stage/)).toBeNull();
    expect(note().queryByRole("checkbox", { name: "Add this task" })).toBeNull();
  });

  test("a failed reading is said", async () => {
    const user = userEvent.setup();
    open(<CrmPage />, routes({ "POST /api/crm/c1/suggest": () => json({ detail: "Today's AI requests are used up." }, 429) }));
    await user.click(await screen.findByRole("button", { name: "Read a note" }));
    const box = await screen.findByRole("textbox", { name: "Paste a signature, an email or a note" });
    await user.type(box, "Hi");
    await user.click(screen.getByRole("button", { name: "Read the note" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Today's AI requests are used up.");
  });

  test("a person who is unticked is not saved, and a changed word is saved", async () => {
    const user = userEvent.setup();
    const calls = open(
      <CrmPage />,
      routes({
        "POST /api/crm/c1/suggest": () => json(proposal),
        "POST /api/tables/t4/rows": () => json([{ id: "co1", cells: {} }], 201),
        "POST /api/tables/t3/rows": () => json([{ id: "p1", cells: {} }], 201),
        "POST /api/crm/c1/tasks": () => json({ id: "k1", text: "Send the quote", day: "2027-02-01", done: false, row: null, person: null }, 201),
      }),
    );
    await readTheNote(user);
    const people = screen.getAllByRole("checkbox", { name: "Save this person" });
    await user.click(people[1]);
    const site = note().getByRole("textbox", { name: "Site" });
    await user.clear(site);
    await user.type(site, "acme.test");
    fireEvent.change(note().getByLabelText("Day"), { target: { value: "2027-03-01" } });
    await user.click(screen.getByRole("button", { name: "Save the ticked lines" }));
    expect(await screen.findByRole("status")).toHaveTextContent("Saved 3 lines.");
    expect(calls.find((call) => call.route === "POST /api/tables/t4/rows")?.body).toEqual({ rows: [{ cells: { cn: "Acme", cs: "acme.test" } }] });
    expect(calls.filter((call) => call.route === "POST /api/tables/t3/rows")).toHaveLength(1);
    expect(calls.find((call) => call.route === "POST /api/crm/c1/tasks")?.body).toEqual({ text: "Send the quote", day: "2027-03-01" });
  });

  test("the lines that fail are named, and the words stay so the note can be read again", async () => {
    const user = userEvent.setup();
    open(
      <CrmPage />,
      routes({
        "POST /api/crm/c1/suggest": () => json(proposal),
        "POST /api/tables/t4/rows": () => json({ detail: "A table holds 100 rows." }, 409),
        "POST /api/tables/t3/rows": () => json({ detail: "Nope." }, 409),
        "POST /api/crm/c1/tasks": () => json({ detail: "Pick someone in the team." }, 422),
      }),
    );
    await readTheNote(user);
    const box = screen.getByRole("textbox", { name: "Paste a signature, an email or a note" });
    await user.click(screen.getByRole("button", { name: "Save the ticked lines" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Not saved: company Acme, Ada, Bo, task Send the quote.");
    expect(screen.getByRole("status")).toHaveTextContent("Saved 0 lines.");
    expect(box).toHaveValue("Ada Lovelace, ada@example.com, Acme");
  });

  test("a save with some lines that work keeps only the failed line ticked, so the next save does not repeat the others", async () => {
    const user = userEvent.setup();
    const calls = open(
      <CrmPage />,
      routes({
        "POST /api/crm/c1/suggest": () => json(proposal),
        "POST /api/tables/t4/rows": () => json([{ id: "co1", cells: {} }], 201),
        "POST /api/tables/t3/rows": [() => json({ detail: "Nope." }, 409), () => json([{ id: "p2", cells: {} }], 201)],
        "POST /api/crm/c1/tasks": () => json({ id: "k1", text: "Send the quote", day: "2027-01-01", done: false, row: null, person: null }, 201),
      }),
    );
    await readTheNote(user);
    await user.click(screen.getByRole("button", { name: "Save the ticked lines" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Not saved: Ada.");
    expect(screen.getByRole("status")).toHaveTextContent("Saved 3 lines.");
    expect(screen.getAllByRole("textbox", { name: "Name" })).toHaveLength(1);
    expect(screen.getByRole("textbox", { name: "Name" })).toHaveValue("Ada");
    expect(screen.getByRole("checkbox", { name: "Save this person" })).toBeChecked();
    expect(screen.getByRole("status")).toHaveFocus();
    await user.click(screen.getByRole("button", { name: "Save the ticked lines" }));
    expect(await screen.findByRole("status")).toHaveTextContent("Saved 1 line.");
    expect(calls.filter((call) => call.route === "POST /api/tables/t3/rows")).toHaveLength(3);
    expect(calls.filter((call) => call.route === "POST /api/tables/t4/rows")).toHaveLength(1);
    expect(screen.queryByRole("button", { name: "Save the ticked lines" })).toBeNull();
  });

  test("the words of a person and of the company can be changed, and the task can be unticked", async () => {
    const user = userEvent.setup();
    const calls = open(
      <CrmPage />,
      routes({
        "POST /api/crm/c1/suggest": () => json(proposal),
        "POST /api/tables/t3/rows": () => json([{ id: "p1", cells: {} }], 201),
        "POST /api/tables/t4/rows": () => json([{ id: "co1", cells: {} }], 201),
      }),
    );
    await readTheNote(user);
    const names = note().getAllByRole("textbox", { name: "Name" });
    await user.type(names[0], " Lovelace");
    await user.type(note().getAllByRole("textbox", { name: "Phone" })[0], "+44");
    await user.type(names[2], "!");
    await user.type(note().getAllByRole("textbox", { name: "Email" })[0], "m");
    await user.type(note().getByRole("textbox", { name: "What to do" }), "!");
    await user.click(note().getByRole("checkbox", { name: "Add this task" }));
    await user.click(note().getByRole("button", { name: "Save the ticked lines" }));
    await waitFor(() => expect(calls.some((call) => call.route === "POST /api/tables/t3/rows")).toBe(true));
    expect(calls.find((call) => call.route === "POST /api/tables/t3/rows")?.body).toEqual({ rows: [{ cells: { n: "Ada Lovelace", e: "ada@example.comm", p: "+44", co: { add: ["co1"], remove: [] } } }] });
    expect(calls.some((call) => call.route === "POST /api/crm/c1/tasks")).toBe(false);
  });

  test("with every line unticked there is nothing to save", async () => {
    const user = userEvent.setup();
    open(<CrmPage />, routes({ "POST /api/crm/c1/suggest": () => json({ people: [{ name: "Bo", email: null, phone: null, company: null }], company: null, task: null, stage: null }) }));
    await readTheNote(user);
    await user.click(screen.getByRole("checkbox", { name: "Save this person" }));
    expect(screen.getByRole("button", { name: "Save the ticked lines" })).toBeDisabled();
  });

  test("a site that is emptied is saved as empty", async () => {
    const user = userEvent.setup();
    const calls = open(<CrmPage />, routes({ "POST /api/crm/c1/suggest": () => json({ people: [], company: { name: "Acme", site: "x" }, task: null, stage: null }), "POST /api/tables/t4/rows": () => json([{ id: "co1", cells: {} }], 201) }));
    await readTheNote(user);
    await user.clear(note().getByRole("textbox", { name: "Site" }));
    await user.click(screen.getByRole("checkbox", { name: "Save this company" }));
    await user.click(screen.getByRole("checkbox", { name: "Save this company" }));
    await user.click(screen.getByRole("button", { name: "Save the ticked lines" }));
    await waitFor(() => expect(calls.some((call) => call.route === "POST /api/tables/t4/rows")).toBe(true));
    expect(calls.find((call) => call.route === "POST /api/tables/t4/rows")?.body).toEqual({ rows: [{ cells: { cn: "Acme", cs: null } }] });
  });

  test("the note reader is off with AI off, and a viewer has none", async () => {
    open(<CrmPage />, routes({ "GET /api/config": () => on(false) }));
    await screen.findByRole("heading", { name: "Tasks" });
    expect(screen.queryByRole("button", { name: "Read a note" })).toBeNull();
  });

  test("a viewer does not see the note reader", async () => {
    open(<CrmPage />, routes({}, "viewer"));
    await screen.findByRole("heading", { name: "Tasks" });
    expect(screen.queryByRole("button", { name: "Read a note" })).toBeNull();
  });
});

describe("the reader's panel", () => {
  test("Close shuts it, and the lines read are still there when it is opened again", async () => {
    const user = userEvent.setup();
    open(<CrmPage />, routes({ "POST /api/crm/c1/suggest": () => json(proposal) }));
    await readTheNote(user);
    await user.click(note().getByRole("button", { name: "Close" }));
    expect(screen.queryByRole("dialog", { name: "Read a note" })).toBeNull();
    await user.click(screen.getByRole("button", { name: "Read a note" }));
    expect(screen.getByRole("button", { name: "Save the ticked lines" })).toBeInTheDocument();
  });
});
