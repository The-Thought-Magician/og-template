import { act, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, test, vi } from "vitest";
import { Claims } from "@/components/money/claims";
import type { Person } from "@/lib/api";
import { json, open } from "./server";
import { ctxOf, entryOf, ledgerOut, people, viewerCtx } from "./money-fixtures";

const WAITING = "GET /api/ledgers/l1/entries?offset=0&limit=50&state=waiting";
const APPROVED = "GET /api/ledgers/l1/entries?offset=0&limit=50&state=approved";
const claim = entryOf({ id: "e1", what: "Tea", amount: 1250, state: "waiting", claimed_by: "u2", paid_by: "u2" });
const list = (entries: unknown[], count = entries.length) => json({ entries, count, totals: { income: 0, spending: 1250 } });
const twoOwners: Person[] = [people[0], { ...people[1], role: "owner" }];

afterEach(() => vi.restoreAllMocks());

describe("the claims by state", () => {
  test("the waiting claims are listed by default, with what they ask for", async () => {
    open(<Claims ctx={ctxOf()} />, { [WAITING]: () => list([claim]) });
    expect(await screen.findByText(/^1 claim waiting\. .*12\.50 in total\.$/)).toBeInTheDocument();
    expect(screen.getByText(/Claimed by bo@example.com/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Waiting" })).toHaveAttribute("aria-pressed", "true");
  });

  test("another state is read when its tab is pressed, and an empty state says so", async () => {
    const calls = open(<Claims ctx={ctxOf()} />, { [WAITING]: () => list([]), [APPROVED]: () => list([]) });
    expect(await screen.findByText(/No claims here/)).toBeInTheDocument();
    await userEvent.setup().click(screen.getByRole("button", { name: "Approved" }));
    expect(await screen.findByText(/^0 claims approved\./)).toBeInTheDocument();
    expect(calls.at(-1)?.route).toBe(APPROVED);
  });

  test("a claim that was refused says why", async () => {
    open(<Claims ctx={ctxOf()} />, {
      [WAITING]: () => list([entryOf({ id: "e2", what: "Bus", state: "refused", claim_reason: "Not mine", claimed_by: null })]),
    });
    expect(await screen.findByText("Refused: Not mine")).toBeInTheDocument();
    expect(screen.getByText(/Claimed by Not recorded/)).toBeInTheDocument();
  });

  test("the list says Loading, and a failure is said", async () => {
    open(<Claims ctx={ctxOf()} />, { [WAITING]: () => new Promise<Response>(() => {}) });
    expect(await screen.findByRole("status")).toHaveTextContent("Loading");
  });

  test("a failed list is said", async () => {
    open(<Claims ctx={ctxOf()} />, { [WAITING]: () => json({ detail: "The claims are not there." }, 500) });
    expect(await screen.findByRole("alert")).toHaveTextContent("The claims are not there.");
  });

  test("an answer to a tab that was left is not shown", async () => {
    const waiting: ((answer: Response) => void)[] = [];
    const user = userEvent.setup();
    open(<Claims ctx={ctxOf()} />, {
      [WAITING]: () => new Promise<Response>((done) => waiting.push(done)),
      [APPROVED]: () => list([entryOf({ id: "a", what: "Fresh", state: "approved" })]),
    });
    await user.click(await screen.findByRole("button", { name: "Approved" }));
    expect(await screen.findByRole("button", { name: /Fresh/ })).toBeInTheDocument();
    waiting[0](list([claim]));
    expect(screen.queryByRole("button", { name: /Tea/ })).not.toBeInTheDocument();
  });
});

test("a failure of a tab that was left is not shown either", async () => {
  const waiting: ((answer: Response) => void)[] = [];
  open(<Claims ctx={ctxOf()} />, {
    [WAITING]: () => new Promise<Response>((done) => waiting.push(done)),
    [APPROVED]: () => list([]),
  });
  const user = userEvent.setup();
  await user.click(await screen.findByRole("button", { name: "Approved" }));
  expect(await screen.findByText(/^0 claims approved\./)).toBeInTheDocument();
  await act(async () => waiting[0](json({ detail: "Old." }, 500)));
  expect(screen.queryByRole("alert")).not.toBeInTheDocument();
});

describe("what an owner does", () => {
  test("an owner approves a claim, and the list is read again", async () => {
    const calls = open(<Claims ctx={ctxOf()} />, {
      [WAITING]: [() => list([claim]), () => list([])],
      "POST /api/entries/e1/decide": () => json({ ...claim, state: "approved" }),
    });
    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: "Approve Tea" }));
    expect(await screen.findByRole("status")).toHaveTextContent("Tea: approved.");
    expect(calls.find((call) => call.route === "POST /api/entries/e1/decide")?.body).toEqual({ decision: "approve" });
    expect(screen.getByRole("heading", { name: "Claims" })).toHaveFocus();
  });

  test("an owner of an archived ledger sees the claims and decides none", async () => {
    open(<Claims ctx={ctxOf({ ledger: { ...ledgerOut, archived: true }, writable: false })} />, { [WAITING]: () => list([claim]) });
    expect(await screen.findByText(/Claimed by bo@example.com/)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Approve Tea" })).not.toBeInTheDocument();
  });

  test("a refusal needs a reason, which is sent trimmed", async () => {
    const calls = open(<Claims ctx={ctxOf()} />, {
      [WAITING]: () => list([claim]),
      "POST /api/entries/e1/decide": () => json({ ...claim, state: "refused" }),
    });
    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: "Refuse Tea" }));
    await user.type(screen.getByRole("textbox", { name: "Why is it refused?" }), "   ");
    await user.click(screen.getByRole("button", { name: "Refuse the claim" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Say why it is refused.");
    await user.clear(screen.getByRole("textbox", { name: "Why is it refused?" }));
    await user.type(screen.getByRole("textbox", { name: "Why is it refused?" }), " Not mine ");
    await user.click(screen.getByRole("button", { name: "Refuse the claim" }));
    expect(await screen.findByRole("status")).toHaveTextContent("Tea: refused.");
    expect(calls.find((call) => call.route === "POST /api/entries/e1/decide")?.body).toEqual({ decision: "refuse", reason: "Not mine" });
  });

  test("keeping a claim waiting goes back to the buttons", async () => {
    open(<Claims ctx={ctxOf()} />, { [WAITING]: () => list([claim]) });
    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: "Refuse Tea" }));
    await user.click(screen.getByRole("button", { name: "Keep it waiting" }));
    expect(screen.getByRole("button", { name: "Approve Tea" })).toBeInTheDocument();
  });

  test("an approved claim is marked as paid", async () => {
    const calls = open(<Claims ctx={ctxOf()} />, {
      [WAITING]: () => list([entryOf({ id: "e3", what: "Rent", state: "approved", claimed_by: "u2" })]),
      "POST /api/entries/e3/decide": () => json({}),
    });
    await userEvent.setup().click(await screen.findByRole("button", { name: "Mark Rent as paid" }));
    expect(await screen.findByRole("status")).toHaveTextContent("Rent: marked as paid.");
    expect(calls.find((call) => call.route === "POST /api/entries/e3/decide")?.body).toEqual({ decision: "paid" });
  });

  test("a refused decision is said and the claim stays as it was", async () => {
    open(<Claims ctx={ctxOf()} />, {
      [WAITING]: () => list([claim]),
      "POST /api/entries/e1/decide": () => json({ detail: "Nobody approves their own claim." }, 403),
    });
    await userEvent.setup().click(await screen.findByRole("button", { name: "Approve Tea" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Nobody approves their own claim.");
    expect(screen.getByRole("button", { name: "Approve Tea" })).toBeEnabled();
  });

  test("nobody approves their own claim while there is another owner", async () => {
    open(<Claims ctx={ctxOf({ people: twoOwners })} />, { [WAITING]: () => list([entryOf({ id: "m", what: "Mine", state: "waiting", claimed_by: "u1" })]) });
    expect(await screen.findByText(/Claimed by You/)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Approve Mine" })).not.toBeInTheDocument();
  });

  test("the only owner may decide a claim of their own", async () => {
    open(<Claims ctx={ctxOf()} />, { [WAITING]: () => list([entryOf({ id: "m", what: "Mine", state: "waiting", claimed_by: "u1" })]) });
    expect(await screen.findByRole("button", { name: "Approve Mine" })).toBeInTheDocument();
  });

  test("a viewer or a member reads the claims and decides none", async () => {
    open(<Claims ctx={viewerCtx()} />, { [WAITING]: () => list([claim]) });
    expect(await screen.findByText(/Claimed by bo@example.com/)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Approve Tea" })).not.toBeInTheDocument();
  });
});

describe("more claims", () => {
  test("Show more adds the next claims, and a failure there is said", async () => {
    const first = Array.from({ length: 50 }, (_, index) => entryOf({ id: `w${index}`, what: `Claim ${index}`, state: "waiting" }));
    open(<Claims ctx={ctxOf()} />, {
      [WAITING]: () => list(first, 51),
      "GET /api/ledgers/l1/entries?offset=50&limit=50&state=waiting": () => json({ detail: "Not now." }, 500),
    });
    await userEvent.setup().click(await screen.findByRole("button", { name: "Show more" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Not now.");
  });

  test("a Show more answer for an earlier state is left out, and so is its failure", async () => {
    const first = Array.from({ length: 50 }, (_, index) => entryOf({ id: `w${index}`, what: `Claim ${index}`, state: "waiting" }));
    const more: ((answer: Response) => void)[] = [];
    const failing: ((answer: Response) => void)[] = [];
    open(<Claims ctx={ctxOf()} />, {
      [WAITING]: () => list(first, 51),
      "GET /api/ledgers/l1/entries?offset=50&limit=50&state=waiting": [() => new Promise<Response>((done) => more.push(done)), () => new Promise<Response>((done) => failing.push(done))],
      "GET /api/ledgers/l1/entries?offset=0&limit=50&state=refused": () => list([entryOf({ id: "r", what: "Refused one", state: "refused" })]),
    });
    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: "Show more" }));
    await user.click(screen.getByRole("button", { name: "Refused" }));
    expect(await screen.findByText("Refused one")).toBeInTheDocument();
    await act(async () => more[0](list([entryOf({ id: "late", what: "Late claim", state: "waiting" })], 51)));
    expect(screen.queryByText("Late claim")).not.toBeInTheDocument();
    expect(screen.queryByText("Claim 0")).not.toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Waiting" }));
    await user.click(await screen.findByRole("button", { name: "Show more" }));
    await user.click(screen.getByRole("button", { name: "Refused" }));
    expect(await screen.findByText("Refused one")).toBeInTheDocument();
    await act(async () => failing[0](json({ detail: "Too late." }, 500)));
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  });

  test("the next claims are added to the list", async () => {
    const first = Array.from({ length: 50 }, (_, index) => entryOf({ id: `w${index}`, what: `Claim ${index}`, state: "waiting" }));
    open(<Claims ctx={ctxOf()} />, {
      [WAITING]: () => list(first, 51),
      "GET /api/ledgers/l1/entries?offset=50&limit=50&state=waiting": () => list([entryOf({ id: "last", what: "Last claim", state: "waiting" })], 51),
    });
    await userEvent.setup().click(await screen.findByRole("button", { name: "Show more" }));
    expect(await screen.findByRole("button", { name: "Approve Last claim" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Show more" })).not.toBeInTheDocument();
  });
});
