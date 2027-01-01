import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, test } from "vitest";
import { Header } from "@/components/header";
import { SessionProvider } from "@/components/session";
import TablesPage from "@/app/tables/page";
import { Boundary, config, json, notFoundDigest, open, serve, signedOut, user } from "./server";
import { router } from "./navigation";

const on = { "GET /api/config": () => json({ ...config, tables: true }) };
const team = (role: string) => ({ id: "t1", name: "Acme", role, pro: false });
const books = [
  { id: "b1", title: "Clients", colour: "green", archived: false },
  { id: "b2", title: "Old list", colour: "grey", archived: true },
];

describe("the tables overview", () => {
  test("is not there while the feature is off", async () => {
    open(
      <Boundary>
        <TablesPage />
      </Boundary>,
    );
    expect(await screen.findByText(notFoundDigest)).toBeInTheDocument();
  });

  test("shows each team's books, with the archived ones behind a button", async () => {
    const user_ = userEvent.setup();
    open(<TablesPage />, { ...on, "GET /api/teams": () => json([team("member")]), "GET /api/teams/t1/books": () => json(books) });
    expect(await screen.findByRole("link", { name: "Clients" })).toHaveAttribute("href", "/tables/b1");
    expect(screen.queryByRole("link", { name: "Old list" })).not.toBeInTheDocument();
    await user_.click(screen.getByRole("button", { name: "Show archived books" }));
    expect(screen.getByRole("link", { name: "Old list" })).toBeInTheDocument();
    await user_.click(screen.getByRole("button", { name: "Hide archived books" }));
    expect(screen.queryByRole("link", { name: "Old list" })).not.toBeInTheDocument();
  });

  test("brings an archived book back", async () => {
    const user_ = userEvent.setup();
    const calls = open(<TablesPage />, {
      ...on,
      "GET /api/teams": () => json([team("member")]),
      "GET /api/teams/t1/books": () => json(books),
      "POST /api/books/b2": () => new Response(null, { status: 204 }),
    });
    await user_.click(await screen.findByRole("button", { name: "Show archived books" }));
    await user_.click(screen.getByRole("button", { name: "Bring back Old list" }));
    expect(await screen.findByRole("status")).toHaveTextContent("Brought back Old list.");
    expect(calls.find((call) => call.route === "POST /api/books/b2")?.body).toEqual({ archived: false });
  });

  test("a book that cannot be brought back says why, and stays archived", async () => {
    const user_ = userEvent.setup();
    open(<TablesPage />, {
      ...on,
      "GET /api/teams": () => json([team("member")]),
      "GET /api/teams/t1/books": () => json(books),
      "POST /api/books/b2": () => json({ detail: "The book is busy." }, 409),
    });
    await user_.click(await screen.findByRole("button", { name: "Show archived books" }));
    await user_.click(screen.getByRole("button", { name: "Bring back Old list" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("The book is busy.");
    expect(screen.queryByRole("status")).toBeNull();
  });

  test("makes a new book and opens it", async () => {
    const user_ = userEvent.setup();
    const calls = open(<TablesPage />, {
      ...on,
      "GET /api/teams": () => json([team("member")]),
      "GET /api/teams/t1/books": () => json([]),
      "POST /api/teams/t1/books": () => json({ id: "b9", title: "Stock", colour: "red", archived: false }, 201),
    });
    await user_.click(await screen.findByRole("button", { name: "New book" }));
    await user_.type(screen.getByRole("textbox", { name: "Book name" }), "Stock");
    await user_.selectOptions(screen.getByRole("combobox", { name: "Colour" }), "red");
    await user_.click(screen.getByRole("button", { name: "Make the book" }));
    expect(router.push).toHaveBeenCalledWith("/tables/b9");
    expect(calls.find((call) => call.route === "POST /api/teams/t1/books")?.body).toEqual({ title: "Stock", colour: "red" });
  });

  test("the new book panel shuts with its Close button, and the page is as it was", async () => {
    const user_ = userEvent.setup();
    open(<TablesPage />, {
      ...on,
      "GET /api/teams": () => json([team("member")]),
      "GET /api/teams/t1/books": () => json([]),
    });
    await user_.click(await screen.findByRole("button", { name: "New book" }));
    await user_.click(screen.getByRole("button", { name: "Close" }));
    expect(screen.queryByRole("dialog", { name: "New book" })).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "New book" })).toBeInTheDocument();
  });

  test("a failed new book shows its sentence and stays here", async () => {
    const user_ = userEvent.setup();
    open(<TablesPage />, {
      ...on,
      "GET /api/teams": () => json([team("member")]),
      "GET /api/teams/t1/books": () => json([]),
      "POST /api/teams/t1/books": () => json({ detail: "This team has 100 books." }, 409),
    });
    await user_.click(await screen.findByRole("button", { name: "New book" }));
    await user_.type(screen.getByRole("textbox", { name: "Book name" }), "Stock");
    await user_.click(screen.getByRole("button", { name: "Make the book" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("This team has 100 books.");
    expect(screen.getByRole("button", { name: "Make the book" })).toBeEnabled();
  });

  test("a viewer sees the books and no form", async () => {
    open(<TablesPage />, { ...on, "GET /api/teams": () => json([team("viewer")]), "GET /api/teams/t1/books": () => json(books) });
    expect(await screen.findByRole("link", { name: "Clients" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Make the book" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Show archived books" })).toBeInTheDocument();
  });

  test("a team whose books cannot be read shows the sentence in that team", async () => {
    open(<TablesPage />, { ...on, "GET /api/teams": () => json([team("member")]), "GET /api/teams/t1/books": () => json({ detail: "Busy." }, 500) });
    expect(await screen.findByRole("alert")).toHaveTextContent("Busy.");
  });

  test("says when there is no team", async () => {
    open(<TablesPage />, { ...on, "GET /api/teams": () => json([]) });
    expect(await screen.findByText(/You have no team yet/)).toBeInTheDocument();
  });

  test("a failed teams read shows its sentence", async () => {
    open(<TablesPage />, { ...on, "GET /api/teams": () => json({ detail: "Try later." }, 500) });
    expect(await screen.findByRole("alert")).toHaveTextContent("Try later.");
  });

  test("a visitor who is signed out is sent to log in", async () => {
    const calls = serve({ "GET /api/config": () => json({ ...config, tables: true }), "GET /api/auth/me": () => signedOut() });
    render(
      <SessionProvider>
        <TablesPage />
      </SessionProvider>,
    );
    await waitFor(() => expect(router.replace).toHaveBeenCalledWith("/login"));
    expect(calls.some((call) => call.route === "GET /api/auth/me")).toBe(true);
  });
});

describe("the header link", () => {
  test("links to the tables while the feature is on", async () => {
    open(<Header />, { ...on, "GET /api/auth/me": () => json(user) });
    expect(await screen.findByRole("link", { name: "Tables" })).toHaveAttribute("href", "/tables");
  });

  test("has no tables link while the feature is off", async () => {
    open(<Header />, { "GET /api/auth/me": () => json(user) });
    expect(await screen.findByRole("link", { name: "Account" })).toBeInTheDocument();
    expect(screen.queryByRole("link", { name: "Tables" })).not.toBeInTheDocument();
  });
});
