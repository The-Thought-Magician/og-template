import { screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, test, vi } from "vitest";
import BookPage from "@/app/tables/[id]/page";
import Tables from "@/app/tables/page";
import type { Book, BookTable, BookTemplates, BookSummary, TeamSummary } from "@/lib/api";
import { router, url } from "./navigation";
import { Boundary, config, json, open } from "./server";

const on = { "GET /api/config": () => json({ ...config, tables: true }) };
const team: TeamSummary = { id: "t1", name: "Acme", role: "owner", pro: false };
const sprint: BookSummary = { id: "tt1", title: "Sprint", colour: "green", archived: false };
const templates: BookTemplates = {
  ours: [{ key: "stock", title: "Stock list", about: "A list of what you hold." }],
  team: [sprint],
};
const made: BookSummary = { id: "b9", title: "Plan", colour: "blue", archived: false };
const tasks: BookTable = {
  id: "t1",
  title: "Tasks",
  rows: 0,
  columns: [{ id: "c1", title: "Name", kind: "text", options: {} }],
  views: [{ id: "v1", title: "Grid", kind: "grid", options: {}, shared: null }],
};
const book = (role: Book["role"]): Book => ({ id: "i1", title: "Plan", colour: "blue", archived: false, team_id: "t1", role, people: [], tables: [tasks] });
const rowsOf = { "POST /api/tables/t1/query": () => json({ rows: [], total: 0, next: null }) };
const listing = (ofTeam: BookSummary[]) => ({
  "GET /api/teams": () => json([team]),
  "GET /api/teams/t1/books": () => json([]),
  "GET /api/teams/t1/book-templates": () => json({ ours: templates.ours, team: ofTeam }),
});

beforeEach(() => {
  vi.clearAllMocks();
});

afterEach(() => {
  url.search = "";
});

describe("making a book from a template", () => {
  test("an empty book is made without a template", async () => {
    const calls = open(<Tables />, {
      ...on,
      ...listing([sprint]),
      "POST /api/teams/t1/books": () => json(made, 201),
    });
    await userEvent.click(await screen.findByRole("button", { name: "New book" }));
    await userEvent.type(screen.getByLabelText("Book name"), "Plan");
    await userEvent.click(screen.getByRole("button", { name: "Make the book" }));
    await vi.waitFor(() => expect(router.push).toHaveBeenCalledWith("/tables/b9"));
    expect(calls.find((call) => call.route === "POST /api/teams/t1/books")?.body).toEqual({ title: "Plan", colour: "blue" });
  });

  test("one of our templates is sent by its key, and its about text is shown", async () => {
    const calls = open(<Tables />, { ...on, ...listing([]), "POST /api/teams/t1/books": () => json(made, 201) });
    await userEvent.click(await screen.findByRole("button", { name: "New book" }));
    await userEvent.type(screen.getByLabelText("Book name"), "Plan");
    await userEvent.selectOptions(screen.getByLabelText("Start from"), "ours:stock");
    expect(screen.getByText("A list of what you hold.")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Make the book" }));
    await vi.waitFor(() => expect(router.push).toHaveBeenCalledWith("/tables/b9"));
    expect(calls.find((call) => call.route === "POST /api/teams/t1/books")?.body).toMatchObject({ template: "stock" });
  });

  test("a template of the team is sent by its id", async () => {
    const calls = open(<Tables />, { ...on, ...listing([sprint]), "POST /api/teams/t1/books": () => json(made, 201) });
    await userEvent.click(await screen.findByRole("button", { name: "New book" }));
    await userEvent.type(screen.getByLabelText("Book name"), "Plan");
    await userEvent.selectOptions(screen.getByLabelText("Start from"), "team:tt1");
    await userEvent.click(screen.getByRole("button", { name: "Make the book" }));
    await vi.waitFor(() => expect(router.push).toHaveBeenCalledWith("/tables/b9"));
    expect(calls.find((call) => call.route === "POST /api/teams/t1/books")?.body).toMatchObject({ template: "tt1" });
  });

  test("says why a book could not be made", async () => {
    open(<Tables />, {
      ...on,
      ...listing([]),
      "POST /api/teams/t1/books": () => json({ detail: "That template does not exist." }, 422),
    });
    await userEvent.click(await screen.findByRole("button", { name: "New book" }));
    await userEvent.type(screen.getByLabelText("Book name"), "Plan");
    await userEvent.click(screen.getByRole("button", { name: "Make the book" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("That template does not exist.");
  });
});

describe("the team's templates", () => {
  test("an owner removes a template after asking, and the list is read again", async () => {
    const calls = open(<Tables />, {
      ...on,
      "GET /api/teams": () => json([team]),
      "GET /api/teams/t1/books": () => json([]),
      "GET /api/teams/t1/book-templates": [() => json({ ours: templates.ours, team: [sprint] }), () => json({ ours: templates.ours, team: [] })],
      "DELETE /api/books/tt1": () => new Response(null, { status: 204 }),
    });
    await userEvent.click(await screen.findByRole("button", { name: "Remove the template Sprint" }));
    await userEvent.click(screen.getByRole("button", { name: "Remove the template" }));
    expect(await screen.findByText("Removed the template Sprint.")).toBeInTheDocument();
    expect(calls.filter((call) => call.route === "GET /api/teams/t1/book-templates")).toHaveLength(2);
    expect(screen.queryByRole("heading", { name: "Templates of the team" })).not.toBeInTheDocument();
  });

  test("a member sees the templates and no way to remove one", async () => {
    open(<Tables />, { ...on, "GET /api/teams": () => json([{ ...team, role: "member" }]), "GET /api/teams/t1/books": () => json([]), "GET /api/teams/t1/book-templates": () => json({ ours: [], team: [sprint] }) });
    expect(await screen.findByRole("heading", { name: "Templates of the team" })).toBeInTheDocument();
    expect(screen.getAllByText("Sprint").length).toBeGreaterThan(0);
    expect(screen.queryByRole("button", { name: "Remove the template Sprint" })).not.toBeInTheDocument();
  });
});

describe("saving a book as a template", () => {
  test("keeps the tables and sends rows false when the box is not ticked", async () => {
    const calls = open(
      <Boundary>
        <BookPage />
      </Boundary>,
      { ...on, ...rowsOf, "GET /api/books/i1": () => json(book("member")), "POST /api/books/i1/template": () => json(sprint, 201) },
    );
    await userEvent.click(await screen.findByRole("button", { name: "More" }));
    await userEvent.click(await screen.findByRole("button", { name: "Save as template" }));
    await userEvent.click(screen.getByRole("button", { name: "Save the template" }));
    expect(await screen.findByText("Saved Plan as a template.")).toBeInTheDocument();
    expect(calls.find((call) => call.route === "POST /api/books/i1/template")?.body).toEqual({ rows: false });
  });

  test("keeps the rows when the box is ticked", async () => {
    const calls = open(
      <Boundary>
        <BookPage />
      </Boundary>,
      { ...on, ...rowsOf, "GET /api/books/i1": () => json(book("owner")), "POST /api/books/i1/template": () => json(sprint, 201) },
    );
    await userEvent.click(await screen.findByRole("button", { name: "More" }));
    await userEvent.click(await screen.findByRole("button", { name: "Save as template" }));
    await userEvent.click(screen.getByRole("checkbox", { name: "Keep the rows" }));
    await userEvent.click(screen.getByRole("button", { name: "Save the template" }));
    expect(await screen.findByText("Saved Plan as a template.")).toBeInTheDocument();
    expect(calls.find((call) => call.route === "POST /api/books/i1/template")?.body).toEqual({ rows: true });
  });

  test("a viewer does not see the control", async () => {
    open(
      <Boundary>
        <BookPage />
      </Boundary>,
      { ...on, ...rowsOf, "GET /api/books/i1": () => json(book("viewer")) },
    );
    expect(await screen.findByRole("heading", { name: "Plan" })).toBeInTheDocument();
    await userEvent.click(await screen.findByRole("button", { name: "More" }));
    expect(screen.queryByRole("button", { name: "Save as template" })).not.toBeInTheDocument();
  });

  test("says why the book could not be saved", async () => {
    open(
      <Boundary>
        <BookPage />
      </Boundary>,
      {
        ...on,
        ...rowsOf,
        "GET /api/books/i1": () => json(book("member")),
        "POST /api/books/i1/template": () => json({ detail: "A team holds 50 templates." }, 409),
      },
    );
    await userEvent.click(await screen.findByRole("button", { name: "More" }));
    await userEvent.click(await screen.findByRole("button", { name: "Save as template" }));
    await userEvent.click(screen.getByRole("button", { name: "Save the template" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("A team holds 50 templates.");
  });
});
