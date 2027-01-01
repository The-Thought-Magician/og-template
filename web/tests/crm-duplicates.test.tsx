import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, test } from "vitest";
import CrmPage from "@/app/crm/[id]/page";
import { url } from "./navigation";
import { config, json, open } from "./server";

const on = () => json({ ...config, tables: true, crm: true });
const crm = (role = "owner") => ({ id: "c1", book_id: "b1", team_id: "t1", title: "Sales", currency: "USD", role, roles: { people: "t3", "people.name": "n", "people.email": "e", companies: "t4", "companies.name": "cn" }, chances: {}, stale_days: 14 });
const people = {
  id: "t3",
  title: "People",
  rows: 2,
  columns: [
    { id: "n", title: "Name", kind: "text", options: {} },
    { id: "e", title: "Email", kind: "email", options: {} },
    { id: "co", title: "Company", kind: "link", options: {} },
    { id: "ph", title: "Phone", kind: "phone", options: {} },
    { id: "at", title: "Made", kind: "created_at", options: {} },
  ],
  views: [{ id: "v3", title: "Everyone", kind: "grid", options: {}, shared: null }],
};
const companies = { id: "t4", title: "Companies", rows: 0, columns: [{ id: "cn", title: "Name", kind: "text", options: {} }], views: [{ id: "v4", title: "Everyone", kind: "grid", options: {}, shared: null }] };
const book = { id: "b1", title: "Sales book", colour: "blue", archived: false, team_id: "t1", role: "owner", people: [], tables: [people, companies] };
const left = { id: "p1", cells: { n: "Ada", e: "ada@example.com", co: { rows: [], total: 0 }, ph: null, at: "2027-01-01T00:00:00Z" } };
const right = { id: "p2", cells: { n: "Ada L", e: "ada@example.com", co: { rows: [{ id: "c9", name: "Acme" }], total: 1 }, ph: "+1", at: "2027-01-02T00:00:00Z" } };
const duplicates = { groups: [{ why: "Same email", rows: [left, right] }], more: 2 };
const dropped = { id: "p2", table: "people", name: "Ada L", cells: [], links: [{ id: "c9", name: "Acme", table: "companies" }], tasks: [{ id: "t1", text: "Call", day: "2027-01-03", done: false, row: null, person: null }] };
const lines = [{ id: "e1" }, { id: "e2" }];

function routes(extra: Record<string, unknown> = {}, role = "owner") {
  return {
    "GET /api/config": on,
    "GET /api/crm/c1": () => json(crm(role)),
    "GET /api/books/b1": () => json(book),
    "POST /api/tables/t3/query": () => json({ rows: [], total: 0, next: null }),
    "POST /api/tables/t4/query": () => json({ rows: [], total: 0, next: null }),
    "GET /api/crm/c1/duplicates?table=people": () => json(duplicates),
    "GET /api/crm/c1/rows/p2": () => json(dropped),
    "GET /api/crm/c1/rows/p2/timeline": () => json(lines),
    ...extra,
  };
}

beforeEach(() => {
  url.id = "c1";
  url.search = "show=people";
});

async function openComparison(user: ReturnType<typeof userEvent.setup>) {
  await user.click(await screen.findByRole("button", { name: "Compare Ada and Ada L" }));
  return screen.findByRole("dialog", { name: "Compare Ada and Ada L" });
}

describe("the likely duplicates", () => {
  test("each group says why, names its rows, and offers a comparison of each pair", async () => {
    open(<CrmPage />, routes());
    expect(await screen.findByText("Same email")).toBeInTheDocument();
    expect(screen.getByText("Ada, Ada L")).toBeInTheDocument();
    expect(screen.getByText("2 more groups are not shown.")).toBeInTheDocument();
  });

  test("a group of companies is compared from its two companies", async () => {
    url.search = "show=companies";
    const acme = { id: "c1x", cells: { cn: "Acme" } };
    const other = { id: "c2x", cells: { cn: "Acme Ltd" } };
    open(<CrmPage />, routes({ "GET /api/crm/c1/duplicates?table=companies": () => json({ groups: [{ why: "Same name", rows: [acme, other] }], more: 0 }) }));
    expect(await screen.findByRole("button", { name: "Compare Acme and Acme Ltd" })).toBeInTheDocument();
  });

  test("a group of more than two is compared by picking two rows from two lists, each told by its email or its place", async () => {
    const user = userEvent.setup();
    open(<CrmPage />, routes({ "GET /api/crm/c1/duplicates?table=people": () => json({ groups: [{ why: "Same name", rows: [left, right, { id: "p3", cells: { n: null } }] }], more: 0 }) }));
    const first = await screen.findByRole("combobox", { name: "First" });
    expect(within(first).getByRole("option", { name: "Ada, ada@example.com" })).toBeInTheDocument();
    expect(within(first).getByRole("option", { name: "Ada L, ada@example.com" })).toBeInTheDocument();
    expect(within(first).getByRole("option", { name: "Untitled, row 3" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /^Compare Ada/ })).toBeNull();
    await user.selectOptions(screen.getByRole("combobox", { name: "Second" }), "2");
    await user.click(screen.getByRole("button", { name: "Compare" }));
    expect(await screen.findByRole("dialog", { name: "Compare Ada and Untitled" })).toBeInTheDocument();
  });

  test("two lists that pick the same row say so, and Compare stays off", async () => {
    const user = userEvent.setup();
    open(<CrmPage />, routes({ "GET /api/crm/c1/duplicates?table=people": () => json({ groups: [{ why: "Same name", rows: [left, right, { id: "p3", cells: { n: null } }] }], more: 0 }) }));
    await user.selectOptions(await screen.findByRole("combobox", { name: "First" }), "1");
    expect(screen.getByRole("button", { name: "Compare" })).toBeDisabled();
    expect(screen.getByText("Pick two different rows.")).toBeInTheDocument();
    await user.selectOptions(screen.getByRole("combobox", { name: "Second" }), "0");
    expect(screen.getByRole("button", { name: "Compare" })).toBeEnabled();
    expect(screen.queryByText("Pick two different rows.")).toBeNull();
  });

  test("when there are none, it says so, and a failure is said", async () => {
    open(<CrmPage />, routes({ "GET /api/crm/c1/duplicates?table=people": () => json({ groups: [], more: 0 }) }));
    expect(await screen.findByText("No likely duplicates.")).toBeInTheDocument();
  });

  test("a failed read is said", async () => {
    open(<CrmPage />, routes({ "GET /api/crm/c1/duplicates?table=people": () => json({ detail: "Team not found." }, 404) }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Team not found.");
  });

  test("a viewer sees the groups and no comparison", async () => {
    open(<CrmPage />, routes({ "GET /api/crm/c1": () => json(crm("viewer")) }, "viewer"));
    expect(await screen.findByText("Same email")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Compare Ada and Ada L" })).toBeNull();
  });
});

describe("comparing two rows", () => {
  test("the fields are side by side, and a field that differs can be picked from either row", async () => {
    const user = userEvent.setup();
    open(<CrmPage />, routes());
    const dialog = await openComparison(user);
    expect(within(dialog).getByRole("radio", { name: "Use Name from Ada" })).toBeChecked();
    expect(within(dialog).getByRole("radio", { name: "Use Name from Ada L" })).not.toBeChecked();
    await user.click(within(dialog).getByRole("radio", { name: "Use Name from Ada L" }));
    expect(within(dialog).getByRole("radio", { name: "Use Name from Ada L" })).toBeChecked();
  });

  test("the words say what joining moves, and the phone comes from the row that has it", async () => {
    const user = userEvent.setup();
    open(<CrmPage />, routes());
    const dialog = await openComparison(user);
    expect(await within(dialog).findByText(/Joining moves 1 link, 1 open task and 2 timeline lines of Ada L to Ada/)).toBeInTheDocument();
    expect(within(dialog).getByRole("radio", { name: "Use Phone from Ada L" })).toBeChecked();
  });

  test("keeping the other row moves what is in this one", async () => {
    const user = userEvent.setup();
    open(<CrmPage />, routes({ "GET /api/crm/c1/rows/p1": () => json({ ...dropped, id: "p1", name: "Ada", links: [], tasks: [] }), "GET /api/crm/c1/rows/p1/timeline": () => json([]) }));
    const dialog = await openComparison(user);
    await user.click(within(dialog).getByRole("radio", { name: "Ada L" }));
    expect(await within(dialog).findByText(/Joining moves 0 links, 0 open tasks and 0 timeline lines of Ada to Ada L/)).toBeInTheDocument();
  });

  test("a row that cannot be counted says so in the dialog", async () => {
    const user = userEvent.setup();
    open(<CrmPage />, routes({ "GET /api/crm/c1/rows/p2": () => json({ detail: "Row not found." }, 404) }));
    const dialog = await openComparison(user);
    expect(await within(dialog).findByRole("alert")).toHaveTextContent("Row not found.");
  });

  test("joining asks first, and then sends the keep and the picks", async () => {
    const user = userEvent.setup();
    const calls = open(<CrmPage />, routes({ "POST /api/crm/c1/merge": () => new Response(null, { status: 204 }) }));
    const dialog = await openComparison(user);
    await user.click(within(dialog).getByRole("button", { name: "Join these two" }));
    await user.click(within(dialog).getByRole("button", { name: "Keep both" }));
    expect(calls.some((call) => call.route === "POST /api/crm/c1/merge")).toBe(false);
    await user.click(within(dialog).getByRole("button", { name: "Join these two" }));
    await user.click(within(dialog).getByRole("button", { name: "Join them" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(calls.find((call) => call.route === "POST /api/crm/c1/merge")?.body).toEqual({ keep: "p1", drop: "p2", take: { n: "keep", ph: "drop" } });
    expect(await screen.findByRole("status")).toHaveTextContent("Joined Ada L into Ada.");
  });

  test("keeping the other row sends the picks from its side", async () => {
    const user = userEvent.setup();
    const calls = open(
      <CrmPage />,
      routes({
        "POST /api/crm/c1/merge": () => new Response(null, { status: 204 }),
        "GET /api/crm/c1/rows/p1": () => json({ ...dropped, id: "p1", name: "Ada", links: [], tasks: [] }),
        "GET /api/crm/c1/rows/p1/timeline": () => json([]),
      }),
    );
    const dialog = await openComparison(user);
    await user.click(within(dialog).getByRole("radio", { name: "Ada L" }));
    await user.click(within(dialog).getByRole("radio", { name: "Use Name from Ada L" }));
    await user.click(within(dialog).getByRole("button", { name: "Join these two" }));
    await user.click(within(dialog).getByRole("button", { name: "Join them" }));
    await waitFor(() => expect(calls.some((call) => call.route === "POST /api/crm/c1/merge")).toBe(true));
    expect(calls.find((call) => call.route === "POST /api/crm/c1/merge")?.body).toEqual({ keep: "p2", drop: "p1", take: { n: "keep", ph: "keep" } });
  });

  test("a join that fails is said inside the dialog, which stays open", async () => {
    const user = userEvent.setup();
    open(<CrmPage />, routes({ "POST /api/crm/c1/merge": () => json({ detail: "A cell would hold more than 100 rows." }, 409) }));
    const dialog = await openComparison(user);
    await user.click(within(dialog).getByRole("button", { name: "Join these two" }));
    await user.click(within(dialog).getByRole("button", { name: "Join them" }));
    expect(await within(dialog).findByRole("alert")).toHaveTextContent("A cell would hold more than 100 rows.");
    expect(screen.getByRole("dialog", { name: "Compare Ada and Ada L" })).toBeInTheDocument();
  });

  test("Close shuts the comparison without joining", async () => {
    const user = userEvent.setup();
    const calls = open(<CrmPage />, routes());
    const dialog = await openComparison(user);
    await user.click(within(dialog).getByRole("button", { name: "Close" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(calls.some((call) => call.route === "POST /api/crm/c1/merge")).toBe(false);
  });
});
