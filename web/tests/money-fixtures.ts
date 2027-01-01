import { vi } from "vitest";
import type { Category, Entry, LedgerOut, Person, TeamSummary } from "@/lib/api";
import type { Ctx } from "@/lib/money";

export const categories: Category[] = [
  { id: "c1", title: "Food", colour: "blue", kind: "spending", archived: false },
  { id: "c2", title: "Home", colour: "green", kind: "spending", archived: false },
  { id: "c3", title: "Pay", colour: "yellow", kind: "income", archived: false },
  { id: "c4", title: "Old", colour: "grey", kind: "spending", archived: true },
];
export const ledgerOut: LedgerOut = { id: "l1", title: "Flat", currency: "INR", decimals: 2, archived: false, has_entries: true, categories, team_id: "t1", role: "owner" };
export const people: Person[] = [
  { user_id: "u1", name: "Ada", email: "ada@example.com", role: "owner" },
  { user_id: "u2", name: null, email: "bo@example.com", role: "member" },
];
export const team: TeamSummary = { id: "t1", name: "Home", role: "owner", pro: false };

/** The context of a ledger page for an owner who may write, unless the patch says otherwise. */
export function ctxOf(patch: Partial<Ctx> = {}): Ctx {
  return { ledger: ledgerOut, team, people, me: "u1", member: true, owner: true, writable: true, ai: false, reload: vi.fn(async () => {}), ...patch };
}

export function entryOf(patch: Partial<Entry> = {}): Entry {
  return {
    id: "e1",
    kind: "spending",
    amount: 1250,
    day: "2027-01-05",
    category_id: "c1",
    what: "Tea",
    note: null,
    paid_by: "u1",
    made_by: "u1",
    receipt_id: null,
    source: "hand",
    state: "ok",
    claimed_by: null,
    claim_reason: null,
    shares: [],
    ...patch,
  };
}

export const viewerCtx = () => ctxOf({ member: false, owner: false, writable: false, team: { ...team, role: "viewer" } });
