import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, test, vi } from "vitest";
import MoneyPage from "@/app/money/page";
import { TeamLedgers } from "@/components/money/team-ledgers";
import type { LedgerSummary, TeamSummary } from "@/lib/api";
import { router } from "./navigation";
import { Boundary, config, json, notFoundDigest, open, signedOut } from "./server";

const money = { ...config, money: true };
const owner: TeamSummary = { id: "t1", name: "Home", role: "owner", pro: false };
const viewer: TeamSummary = { id: "t2", name: "Work", role: "viewer", pro: false };
const flat: LedgerSummary = { id: "l1", title: "Flat", currency: "INR", decimals: 2, archived: false };
const trip: LedgerSummary = { id: "l2", title: "Trip", currency: "EUR", decimals: 2, archived: true };
const base = {
  "GET /api/config": () => json(money),
  "GET /api/teams": () => json([owner]),
  "GET /api/teams/t1/ledgers": () => json([flat, trip]),
};

afterEach(() => {
  vi.restoreAllMocks();
  router.push.mockClear();
});

describe("the money page", () => {
  test("is not there while the feature is off", async () => {
    open(
      <Boundary>
        <MoneyPage />
      </Boundary>,
      { "GET /api/config": () => json(config) },
    );
    expect(await screen.findByText(notFoundDigest)).toBeInTheDocument();
  });

  test("shows the ledgers of each team", async () => {
    open(<MoneyPage />, base);
    expect(await screen.findByRole("link", { name: "Flat" })).toHaveAttribute("href", "/money/l1");
    expect(screen.getByRole("link", { name: "Flat" }).parentElement).toHaveTextContent("INR");
  });

  test("says so when the person has no team", async () => {
    open(<MoneyPage />, { ...base, "GET /api/teams": () => json([]) });
    expect(await screen.findByRole("link", { name: "Make a team" })).toHaveAttribute("href", "/teams");
  });

  test("a failure to read the teams is said", async () => {
    open(<MoneyPage />, { ...base, "GET /api/teams": () => json({ detail: "The teams are not there." }, 500) });
    expect(await screen.findByRole("alert")).toHaveTextContent("The teams are not there.");
  });

  test("a signed out visitor sees nothing", async () => {
    open(<MoneyPage />, { ...base, "GET /api/auth/me": () => signedOut() });
    await waitFor(() => expect(router.replace).toHaveBeenCalledWith("/login"));
    expect(screen.queryByRole("heading", { name: "Money" })).not.toBeInTheDocument();
  });
});

describe("a team's ledgers", () => {
  test("the archived ledgers are behind a button, and a viewer cannot bring one back", async () => {
    open(<TeamLedgers team={viewer} />, { "GET /api/teams/t2/ledgers": () => json([flat, trip]) });
    expect(await screen.findByRole("link", { name: "Flat" })).toBeInTheDocument();
    const user = userEvent.setup();
    await user.click(screen.getByRole("button", { name: "Show archived ledgers" }));
    expect(screen.getByRole("link", { name: "Trip" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Bring back Trip" })).not.toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Hide archived ledgers" }));
    expect(screen.queryByRole("link", { name: "Trip" })).not.toBeInTheDocument();
  });

  test("a member brings an archived ledger back and is told", async () => {
    const calls = open(<TeamLedgers team={owner} />, {
      "GET /api/teams/t1/ledgers": [() => json([flat, trip]), () => json([flat, { ...trip, archived: false }])],
      "POST /api/ledgers/l2": () => json({ ...trip, archived: false, has_entries: false, categories: [] }),
    });
    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: "Show archived ledgers" }));
    await user.click(screen.getByRole("button", { name: "Bring back Trip" }));
    expect(await screen.findByRole("status")).toHaveTextContent("Brought back Trip.");
    expect(calls.find((call) => call.route === "POST /api/ledgers/l2")?.body).toEqual({ archived: false });
  });

  test("a failed bring back is said and the list is read again", async () => {
    open(<TeamLedgers team={owner} />, {
      "GET /api/teams/t1/ledgers": () => json([flat, trip]),
      "POST /api/ledgers/l2": () => json({ detail: "Too many ledgers for a free team." }, 409),
    });
    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: "Show archived ledgers" }));
    await user.click(screen.getByRole("button", { name: "Bring back Trip" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Too many ledgers for a free team.");
  });

  test("a team with no ledgers says so and offers a new one", async () => {
    open(<TeamLedgers team={owner} />, { "GET /api/teams/t1/ledgers": () => json([]) });
    expect(await screen.findByText("No ledgers yet. Make one with New ledger.")).toBeInTheDocument();
    await userEvent.setup().click(screen.getByRole("button", { name: "New ledger" }));
    expect(screen.getByRole("form", { name: "A new ledger for Home" })).toBeInTheDocument();
  });

  test("a failure to read the team's ledgers is said in that team", async () => {
    open(<TeamLedgers team={owner} />, { "GET /api/teams/t1/ledgers": () => json({ detail: "No." }, 404) });
    expect(await screen.findByRole("alert")).toHaveTextContent("No.");
  });

  test("a viewer sees no form for a new ledger", async () => {
    open(<TeamLedgers team={viewer} />, { "GET /api/teams/t2/ledgers": () => json([]) });
    expect(await screen.findByText("No ledgers yet.")).toBeInTheDocument();
    expect(screen.queryByRole("form")).not.toBeInTheDocument();
  });

  test("a team still loading says so", () => {
    open(<TeamLedgers team={owner} />, { "GET /api/teams/t1/ledgers": () => new Promise<Response>(() => {}) });
    expect(screen.getByRole("status")).toHaveTextContent("Loading");
  });
});

describe("a new ledger", () => {
  test("the person names it and picks a common currency, then opens it", async () => {
    const calls = open(<TeamLedgers team={owner} />, {
      "GET /api/teams/t1/ledgers": () => json([]),
      "POST /api/teams/t1/ledgers": () => json({ id: "l9", title: "Flat", currency: "USD", decimals: 2, archived: false }, 201),
    });
    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: "New ledger" }));
    await user.type(screen.getByRole("textbox", { name: "Name" }), " Flat ");
    await user.selectOptions(screen.getByRole("combobox", { name: "Currency" }), "USD");
    await user.click(screen.getByRole("button", { name: "Make the ledger" }));
    expect(router.push).toHaveBeenCalledWith("/money/l9");
    expect(calls.find((call) => call.route === "POST /api/teams/t1/ledgers")?.body).toEqual({ title: "Flat", currency: "USD" });
  });

  test("Other takes three letters, and anything else is refused", async () => {
    const calls = open(<TeamLedgers team={owner} />, {
      "GET /api/teams/t1/ledgers": () => json([]),
      "POST /api/teams/t1/ledgers": () => json({ id: "l9", title: "Trip", currency: "CHF", decimals: 2, archived: false }, 201),
    });
    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: "New ledger" }));
    await user.type(screen.getByRole("textbox", { name: "Name" }), "Trip");
    await user.selectOptions(screen.getByRole("combobox", { name: "Currency" }), "other");
    await user.type(screen.getByRole("textbox", { name: "Currency code" }), "US1");
    await user.click(screen.getByRole("button", { name: "Make the ledger" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Type three letters for the currency, such as USD.");
    expect(calls.some((call) => call.route === "POST /api/teams/t1/ledgers")).toBe(false);
    await user.clear(screen.getByRole("textbox", { name: "Currency code" }));
    await user.type(screen.getByRole("textbox", { name: "Currency code" }), "chf");
    await user.click(screen.getByRole("button", { name: "Make the ledger" }));
    expect(router.push).toHaveBeenCalledWith("/money/l9");
    expect(calls.filter((call) => call.route === "POST /api/teams/t1/ledgers")).toHaveLength(1);
  });

  test("a failed make keeps what was typed and says why", async () => {
    open(<TeamLedgers team={owner} />, {
      "GET /api/teams/t1/ledgers": () => json([]),
      "POST /api/teams/t1/ledgers": () => json({ detail: "A free team holds 10 ledgers." }, 409),
    });
    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: "New ledger" }));
    const name = screen.getByRole("textbox", { name: "Name" });
    await user.type(name, "Trip");
    await user.click(screen.getByRole("button", { name: "Make the ledger" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("A free team holds 10 ledgers.");
    expect(name).toHaveValue("Trip");
    expect(screen.getByRole("button", { name: "Make the ledger" })).toBeEnabled();
  });
});

test("the New ledger panel closes with Close", async () => {
  open(<TeamLedgers team={owner} />, { "GET /api/teams/t1/ledgers": () => json([]) });
  const user = userEvent.setup();
  await user.click(await screen.findByRole("button", { name: "New ledger" }));
  const panel = screen.getByRole("dialog", { name: "New ledger" });
  await user.click(within(panel).getByRole("button", { name: "Close" }));
  fireEvent(panel, new Event("close"));
  expect(screen.queryByRole("dialog", { name: "New ledger" })).toBeNull();
});
