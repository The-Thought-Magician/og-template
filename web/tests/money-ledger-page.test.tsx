import { screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, test } from "vitest";
import LedgerRoute from "@/app/money/[id]/page";
import { LedgerPage } from "@/components/money/ledger-page";
import { url } from "./navigation";
import { Boundary, config, json, notFoundDigest, open, signedOut } from "./server";
import { ledgerOut, people, team } from "./money-fixtures";

const TEAMS = "GET /api/teams";
const LEDGERS = "GET /api/teams/t1/ledgers";
const ONE = "GET /api/ledgers/l1";
const TEAM = "GET /api/teams/t1";
const routes = (role: "owner" | "viewer" = "owner", ledger = ledgerOut) => ({
  "GET /api/config": () => json({ ...config, money: true }),
  [ONE]: () => json({ ...ledger, role }),
  [TEAM]: () => json({ ...team, role, people, limits: null, invites: [], ai_reads_rows: false }),
  "POST /api/teams/t1/ledgers": () => json({}),
});

afterEach(() => {
  url.id = "i1";
  url.search = "";
});

describe("the ledger route", () => {
  test("the page is not there while the feature is off", async () => {
    url.id = "l1";
    open(
      <Boundary>
        <LedgerRoute />
      </Boundary>,
      { "GET /api/config": () => json(config) },
    );
    expect(await screen.findByText(notFoundDigest)).toBeInTheDocument();
  });

  test("the page reads the ledger alone, not the ledgers of every team", async () => {
    url.id = "l1";
    const calls = open(<LedgerRoute />, routes());
    expect(await screen.findByRole("heading", { name: "Flat" })).toBeInTheDocument();
    const routesCalled = calls.map((call) => call.route);
    expect(routesCalled).toContain(ONE);
    expect(routesCalled).not.toContain(TEAMS);
    expect(routesCalled).not.toContain(LEDGERS);
  });

  test("a signed in person sees the ledger's page", async () => {
    url.id = "l1";
    open(<LedgerRoute />, routes());
    expect(await screen.findByRole("heading", { name: "Flat" })).toBeInTheDocument();
  });
});

describe("the ledger page", () => {
  test("the sections are links, and the month is the one shown when none is named", async () => {
    open(<LedgerPage id="l1" />, { ...routes(), "GET /api/ledgers/l1/months/": () => json({}) });
    const nav = await screen.findByRole("navigation", { name: "Ledger sections" });
    expect(nav.querySelectorAll("a")).toHaveLength(8);
    expect(screen.getByRole("link", { name: "This month" })).toHaveAttribute("aria-current", "page");
    expect(screen.getByRole("link", { name: "This month" })).toHaveClass("aria-[current=page]:text-foreground");
    expect(screen.getByRole("link", { name: "Budgets" })).not.toHaveAttribute("aria-current");
    expect(screen.getByRole("link", { name: "Budgets" })).toHaveAttribute("href", "/money/l1?show=budgets");
  });

  test("a named section is shown, and an unknown one is the month", async () => {
    url.search = "show=settings";
    open(<LedgerPage id="l1" />, routes());
    expect(await screen.findByRole("heading", { name: "Settings" })).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Settings" })).toHaveAttribute("aria-current", "page");
  });

  test("an unknown section name shows the month", async () => {
    url.search = "show=nothing";
    open(<LedgerPage id="l1" />, routes());
    expect(await screen.findByRole("link", { name: "This month" })).toHaveAttribute("aria-current", "page");
  });

  test("an archived ledger says so, and a member is told how to bring it back", async () => {
    open(<LedgerPage id="l1" />, routes("owner", { ...ledgerOut, archived: true }));
    expect(await screen.findByText("This ledger is archived. Bring it back in Settings to add or change things.")).toBeInTheDocument();
  });

  test("an archived ledger seen by a viewer says only that it is archived", async () => {
    open(<LedgerPage id="l1" />, routes("viewer", { ...ledgerOut, archived: true }));
    expect(await screen.findByText("This ledger is archived.")).toBeInTheDocument();
  });

  test("a ledger the person cannot see is said to be not there", async () => {
    open(<LedgerPage id="l9" />, { ...routes(), "GET /api/ledgers/l9": () => json({ detail: "Not found." }, 404) });
    expect(await screen.findByText("This ledger is not there, or you cannot see it.")).toBeInTheDocument();
  });

  test("the page says Loading while it is read", async () => {
    open(<LedgerPage id="l1" />, { [ONE]: () => new Promise<Response>(() => {}) });
    expect(await screen.findByRole("status")).toHaveTextContent("Loading");
  });

  test("a failure to read the ledger is said", async () => {
    open(<LedgerPage id="l1" />, { [ONE]: () => json({ detail: "The ledger is not there." }, 500) });
    expect(await screen.findByRole("alert")).toHaveTextContent("The ledger is not there.");
  });

  test("a visitor whose sign in is gone sees Loading, not the ledger", async () => {
    open(<LedgerPage id="l1" />, { ...routes(), "GET /api/auth/me": () => signedOut() });
    expect(await screen.findByRole("status")).toHaveTextContent("Loading");
  });

  test("a section's link moves the person to that section", async () => {
    open(<LedgerPage id="l1" />, routes());
    const user = userEvent.setup();
    await user.click(await screen.findByRole("link", { name: "Claims" }));
    expect(screen.getByRole("link", { name: "Claims" })).toHaveAttribute("href", "/money/l1?show=claims");
  });
});
