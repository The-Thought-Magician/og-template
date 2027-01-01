import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, test } from "vitest";
import CrmPage from "@/app/crm/[id]/page";
import { url } from "./navigation";
import { Boundary, json, notFoundDigest, open } from "./server";

const on = () => json({ app_name: "Acme", insights: false, ai: false, boards: false, tables: true, meetings: false, talk: false, teams: true, payments: false, invoices: false, portal: false, files: false, free_daily_limit: 5, pro_daily_limit: 50, pro_price: null, sign_in: [], realtime: false, platforms: {}, settings: {}, connect_sites: [], crm: true });
const roles = { people: "t3", "people.name": "c1", "people.email": "c2", companies: "t4", "companies.name": "c4" };
const crm = (role = "owner") => ({ id: "c1", book_id: "b1", team_id: "t1", title: "Sales", currency: "USD", role, roles, chances: {}, stale_days: 14 });
const people = {
  id: "t3",
  title: "People",
  rows: 2,
  columns: [
    { id: "c1", title: "Name", kind: "text", options: {} },
    { id: "c2", title: "Email", kind: "email", options: {} },
  ],
  views: [{ id: "v3", title: "Everyone", kind: "grid", options: {}, shared: null }],
};
const companies = { id: "t4", title: "Companies", rows: 0, columns: [{ id: "c4", title: "Name", kind: "text", options: {} }], views: [{ id: "v4", title: "Everyone", kind: "grid", options: {}, shared: null }] };
const book = (tables: unknown[] = [people, companies]) => ({ id: "b1", title: "Sales book", colour: "blue", archived: false, team_id: "t1", role: "owner", people: [], tables });
const rows = { rows: [{ id: "p1", cells: { c1: "Ada", c2: "ada@example.com" } }, { id: "p2", cells: { c1: "Bo", c2: "" } }], total: 2, next: null };
const look = (count: number) => ({ columns: [{ title: "Name", kind: "text", samples: ["Ada"] }, { title: "Mail", kind: "email", samples: [] }], rows: count });
const importInto = (pairs: { from: string; to: string }[]) => `POST /api/crm/c1/import?into=${encodeURIComponent(JSON.stringify({ into: "existing", table: "t3", columns: pairs }))}`;
const made = {
  imported: { book_id: "b1", table_id: "t3", rows: 2, left_out: {} },
  duplicates: { groups: [{ why: "Same email", rows: [{ id: "p1", cells: { c1: "Ada" } }, { id: "p3", cells: { c1: null } }] }], more: 1 },
};

function routes(extra: Record<string, unknown> = {}, role = "owner") {
  return {
    "GET /api/config": on,
    "GET /api/crm/c1": () => json(crm(role)),
    "GET /api/books/b1": () => json(book()),
    "POST /api/tables/t3/query": () => json(rows),
    "POST /api/tables/t4/query": () => json({ rows: [], total: 0, next: null }),
    "GET /api/crm/c1/duplicates?table=people": () => json({ groups: [], more: 0 }),
    "GET /api/crm/c1/duplicates?table=companies": () => json({ groups: [], more: 0 }),
    ...extra,
  };
}

beforeEach(() => {
  url.id = "c1";
  url.search = "show=people";
});

describe("people and companies", () => {
  test("the people table is the Tables grid, and each row links to its record", async () => {
    open(<CrmPage />, routes());
    expect(await screen.findByRole("link", { name: "Record of row 1" })).toHaveAttribute("href", "/crm/c1/p1");
    expect(screen.getByRole("link", { name: "Record of row 2" })).toHaveAttribute("href", "/crm/c1/p2");
    expect(screen.getByRole("heading", { name: "People" })).toBeInTheDocument();
  });

  test("the search of the table asks the rows again", async () => {
    const user = userEvent.setup();
    const calls = open(<CrmPage />, routes());
    await screen.findByRole("link", { name: "Record of row 1" });
    await user.type(screen.getByRole("searchbox", { name: "Search this table" }), "Ada");
    await waitFor(() => expect(calls.filter((call) => call.route === "POST /api/tables/t3/query").at(-1)?.body).toEqual(expect.objectContaining({ search: "Ada" })));
  });

  test("the companies table is shown in the same way", async () => {
    url.search = "show=companies";
    open(<CrmPage />, routes({ "GET /api/crm/c1": () => json(crm()) }));
    expect(await screen.findByRole("heading", { name: "Companies" })).toBeInTheDocument();
  });

  test("a book that is gone is said", async () => {
    open(<CrmPage />, routes({ "GET /api/books/b1": () => json({ detail: "Not found." }, 404) }));
    expect(await screen.findByRole("alert")).toHaveTextContent("The book of this CRM is not there.");
  });

  test("a book that cannot be read says why", async () => {
    open(<CrmPage />, routes({ "GET /api/books/b1": () => json({ detail: "Something went wrong. Try again." }, 500) }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Something went wrong.");
  });

  test("a book with no table for this kind says so", async () => {
    open(<CrmPage />, routes({ "GET /api/books/b1": () => json(book([companies])) }));
    expect(await screen.findByRole("alert")).toHaveTextContent("This CRM has no people table.");
  });

  test("the page is not found for a CRM that does not exist", async () => {
    url.id = "c9";
    open(
      <Boundary>
        <CrmPage />
      </Boundary>,
      routes({ "GET /api/crm/c9": () => json({ detail: "Not found." }, 404) }),
    );
    expect(await screen.findByText(notFoundDigest)).toBeInTheDocument();
  });

  test("a viewer sees the table and no import", async () => {
    open(<CrmPage />, routes({}, "viewer"));
    await screen.findByRole("link", { name: "Record of row 1" });
    expect(screen.queryByRole("button", { name: "Import a CSV file" })).toBeNull();
  });
});

describe("importing a CSV file", () => {
  test("the file is read, its columns paired by title, and the rows imported", async () => {
    const user = userEvent.setup();
    const calls = open(
      <CrmPage />,
      routes({
        "POST /api/teams/t1/import/csv/look": () => json(look(2)),
        [importInto([{ from: "Name", to: "c1" }, { from: "Mail", to: "c2" }])]: () => json(made, 201),
      }),
    );
    fireEvent.click(await screen.findByRole("button", { name: "Import a CSV file" }));
    await user.upload(await screen.findByLabelText("CSV file of people"), new File(["Name,Mail\nAda,a@x"], "people.csv", { type: "text/csv" }));
    expect(await screen.findByText("2 rows in the file. Pair each column with a column of the table, or leave it out.")).toBeInTheDocument();
    await user.selectOptions(screen.getByRole("combobox", { name: "Column of the table for Mail" }), "c2");
    await user.click(screen.getByRole("button", { name: "Import the file" }));
    expect(await screen.findByRole("status")).toHaveTextContent("Imported the file.");
    expect(calls.some((call) => call.route === "POST /api/teams/t1/import/csv/look")).toBe(true);
  });

  test("the likely duplicates are listed with a link to each record", async () => {
    const user = userEvent.setup();
    open(
      <CrmPage />,
      routes({
        "POST /api/teams/t1/import/csv/look": () => json(look(1)),
        [importInto([{ from: "Name", to: "c1" }])]: () => json(made, 201),
      }),
    );
    fireEvent.click(await screen.findByRole("button", { name: "Import a CSV file" }));
    await user.upload(await screen.findByLabelText("CSV file of people"), new File(["Name"], "people.csv", { type: "text/csv" }));
    await user.click(await screen.findByRole("button", { name: "Import the file" }));
    const list = within(await screen.findByRole("region", { name: "Likely duplicates from this file" })).getByRole("list");
    expect(within(list).getByRole("link", { name: "Ada" })).toHaveAttribute("href", "/crm/c1/p1");
    expect(within(list).getByText("Same email:")).toBeInTheDocument();
    expect(screen.getByText("1 more groups are not shown.")).toBeInTheDocument();
  });

  test("no duplicate is said so", async () => {
    const user = userEvent.setup();
    open(
      <CrmPage />,
      routes({
        "POST /api/teams/t1/import/csv/look": () => json(look(1)),
        [importInto([{ from: "Name", to: "c1" }])]: () => json({ ...made, duplicates: { groups: [], more: 0 } }, 201),
      }),
    );
    fireEvent.click(await screen.findByRole("button", { name: "Import a CSV file" }));
    await user.upload(await screen.findByLabelText("CSV file of people"), new File(["Name"], "people.csv", { type: "text/csv" }));
    await user.click(await screen.findByRole("button", { name: "Import the file" }));
    expect(await screen.findByText("No likely duplicates in this file.")).toBeInTheDocument();
  });

  test("a column left out is not sent, and with none paired the import is off", async () => {
    const user = userEvent.setup();
    const calls = open(<CrmPage />, routes({ "POST /api/teams/t1/import/csv/look": () => json(look(1)) }));
    fireEvent.click(await screen.findByRole("button", { name: "Import a CSV file" }));
    await user.upload(await screen.findByLabelText("CSV file of people"), new File(["Name"], "people.csv", { type: "text/csv" }));
    await user.selectOptions(await screen.findByRole("combobox", { name: "Column of the table for Name" }), "");
    expect(screen.getByRole("button", { name: "Import the file" })).toBeDisabled();
    expect(calls.some((call) => call.route.includes("/import?into="))).toBe(false);
  });

  test("a file that cannot be read is said, and nothing is imported", async () => {
    const user = userEvent.setup();
    open(<CrmPage />, routes({ "POST /api/teams/t1/import/csv/look": () => json({ detail: "That file cannot be read." }, 422) }));
    fireEvent.click(await screen.findByRole("button", { name: "Import a CSV file" }));
    await user.upload(await screen.findByLabelText("CSV file of people"), new File(["\u0000"], "bad.csv", { type: "text/csv" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("That file cannot be read.");
    expect(screen.queryByRole("button", { name: "Import the file" })).toBeNull();
  });

  test("a failed import keeps the columns and says why", async () => {
    const user = userEvent.setup();
    open(
      <CrmPage />,
      routes({
        "POST /api/teams/t1/import/csv/look": () => json(look(1)),
        [importInto([{ from: "Name", to: "c1" }])]: () => json({ detail: "A table holds 100 rows." }, 409),
      }),
    );
    fireEvent.click(await screen.findByRole("button", { name: "Import a CSV file" }));
    await user.upload(await screen.findByLabelText("CSV file of people"), new File(["Name"], "people.csv", { type: "text/csv" }));
    await user.click(await screen.findByRole("button", { name: "Import the file" }));
    expect(await within(screen.getByRole("dialog", { name: "Import a CSV file" })).findByRole("alert")).toHaveTextContent("A table holds 100 rows.");
    expect(screen.getByRole("button", { name: "Import the file" })).toBeEnabled();
  });

  test("a cancelled file choice does nothing", async () => {
    const calls = open(<CrmPage />, routes());
    fireEvent.click(await screen.findByRole("button", { name: "Import a CSV file" }));
    const input = await screen.findByLabelText("CSV file of people");
    Object.defineProperty(input, "files", { value: [] });
    fireEvent.change(input, { target: {} });
    expect(calls.some((call) => call.route.includes("/import/csv/look"))).toBe(false);
    expect(screen.queryByRole("button", { name: "Import the file" })).toBeNull();
  });
});

describe("the import panel", () => {
  test("Close shuts the panel without reading a file", async () => {
    const user = userEvent.setup();
    const calls = open(<CrmPage />, routes());
    await user.click(await screen.findByRole("button", { name: "Import a CSV file" }));
    expect(screen.getByLabelText("CSV file of people")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Close" }));
    expect(screen.queryByLabelText("CSV file of people")).toBeNull();
    expect(calls.some((call) => call.route.includes("/import/csv/look"))).toBe(false);
  });
});
