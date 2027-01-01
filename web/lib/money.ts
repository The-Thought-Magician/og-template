import { api, ApiError, request, showLedger, type BankPlan, type BudgetRow, type Draft, type Entry, type EntryIn, type LedgerOut, type Person, type Split, type Team, type TeamSummary } from "./api";
import { put } from "./files";
import { localeOf } from "./currency";

/** What a ledger page knows: the ledger, the team it belongs to, its people, and what the person may do. */
export type Ctx = {
  ledger: LedgerOut;
  team: TeamSummary;
  people: Person[];
  me: string;
  member: boolean;
  owner: boolean;
  /** A member of an open ledger: may add and change things. */
  writable: boolean;
  ai: boolean;
  reload: () => Promise<void>;
};

export type EntryFilter = { month?: string; category?: string; person?: string; text?: string; kind?: "spending" | "income"; state?: Entry["state"] };

/** The entry form. Amounts are typed text until they are sent. Empty strings mean "not given". */
export type EntryForm = { amount: string; what: string; category: string; day: string; paidBy: string; note: string; split: Split | null; receipt: string };

export const COMMON_CURRENCIES = ["INR", "USD", "EUR", "GBP", "AED", "AUD", "CAD", "JPY", "SGD", "CHF"];
export const OTHER = "other";

const pad = (value: number) => String(value).padStart(2, "0");
const MAX_UNITS = 1e15;
const SAFE_LINK = ["https:", "http:", "mailto:", "tel:"];

/** A three letter code in capitals, such as INR. Null when the text is not one. */
export function currencyCode(text: string): string | null {
  const code = text.trim().toUpperCase();
  return /^[A-Z]{3}$/.test(code) ? code : null;
}

/** Typed money to whole smallest units, zero allowed. Split at the point, padded, joined: no floats. Null when it is not a valid amount. */
export function parseUnits(text: string, decimals: number): number | null {
  const clean = text.trim().replace(/[ ,]/g, "");
  const match = /^(\d*)(?:\.(\d*))?$/.exec(clean);
  if (!match) return null;
  const whole = match[1];
  const part = match[2] ?? "";
  if (whole === "" && part === "") return null;
  if (part.length > decimals) return null;
  const digits = (whole + part.padEnd(decimals, "0")).replace(/^0+(?=\d)/, "");
  if (digits.length > 16) return null;
  const units = Number(digits);
  return units <= MAX_UNITS ? units : null;
}

/** Typed money above zero, in whole smallest units. Null when it is not one. */
export function parseAmount(text: string, decimals: number): number | null {
  const units = parseUnits(text, decimals);
  return units !== null && units > 0 ? units : null;
}

/** Whole smallest units back to text for a field, with the point in place. No floats. */
export function amountText(units: number, decimals: number): string {
  if (decimals === 0) return String(units);
  const digits = String(units).padStart(decimals + 1, "0");
  return `${digits.slice(0, -decimals)}.${digits.slice(-decimals)}`;
}

/** Money in words, in the currency's own form, such as "₹1,200.00". Only at the edge: the units are shown, never kept. */
export function moneyWords(units: number, currency: string, decimals: number): string {
  return new Intl.NumberFormat(localeOf(currency), { style: "currency", currency, minimumFractionDigits: decimals, maximumFractionDigits: decimals }).format(units / 10 ** decimals);
}

/** Today in the person's own zone, as YYYY-MM-DD. */
export function todayText(now: Date = new Date()): string {
  return `${now.getFullYear()}-${pad(now.getMonth() + 1)}-${pad(now.getDate())}`;
}

export const validMonth = (text: string | null): text is string => text !== null && /^\d{4}-(0[1-9]|1[0-2])$/.test(text);
export const monthOf = (day: string) => day.slice(0, 7);

/** The month `by` months away from `month`, as YYYY-MM. */
export function shiftMonth(month: string, by: number): string {
  const [year, number] = month.split("-").map(Number);
  const index = year * 12 + (number - 1) + by;
  return `${String(Math.floor(index / 12)).padStart(4, "0")}-${pad((index % 12) + 1)}`;
}

/** A month in words, such as "January 2027". Made in UTC, so the local zone cannot move it. */
export function monthWords(month: string): string {
  const [year, number] = month.split("-").map(Number);
  return new Intl.DateTimeFormat(undefined, { month: "long", year: "numeric", timeZone: "UTC" }).format(new Date(Date.UTC(year, number - 1, 1)));
}

/** A month's name alone, such as "December". Made in UTC, like monthWords. */
export function monthName(month: string): string {
  const [year, number] = month.split("-").map(Number);
  return new Intl.DateTimeFormat(undefined, { month: "long", timeZone: "UTC" }).format(new Date(Date.UTC(year, number - 1, 1)));
}

/** A day in words, such as "Friday, 1 January 2027". Made in UTC, never in the local zone. */
export function dayWords(day: string): string {
  const [year, month, date] = day.split("-").map(Number);
  return new Intl.DateTimeFormat(undefined, { dateStyle: "full", timeZone: "UTC" }).format(new Date(Date.UTC(year, month - 1, date)));
}

/** A day in short words for a heading, such as "Fri, 1 January". Made in UTC, like dayWords. */
export function dayShort(day: string): string {
  const [year, month, date] = day.split("-").map(Number);
  return new Intl.DateTimeFormat(undefined, { weekday: "short", day: "numeric", month: "long", timeZone: "UTC" }).format(new Date(Date.UTC(year, month - 1, date)));
}

/** The query of the entries list, without the "?". Only the filters that are set are sent. */
export function entriesQuery(filter: EntryFilter, offset = 0, limit = 50): string {
  const query = new URLSearchParams({ offset: String(offset), limit: String(limit) });
  for (const [key, value] of Object.entries(filter)) if (value) query.set(key, value);
  return query.toString();
}

/** The entries in runs of one day, in the order given. */
export function groupByDay(entries: Entry[]): { day: string; entries: Entry[] }[] {
  const groups: { day: string; entries: Entry[] }[] = [];
  for (const entry of entries) {
    const last = groups.at(-1);
    if (last?.day === entry.day) last.entries.push(entry);
    else groups.push({ day: entry.day, entries: [entry] });
  }
  return groups;
}

/** What went out and what came in, in units. */
export function totalsOf(entries: Entry[]): { out: number; in: number } {
  let out = 0;
  let incoming = 0;
  for (const entry of entries) {
    if (entry.kind === "spending") out += entry.amount;
    else incoming += entry.amount;
  }
  return { out, in: incoming };
}

/** What a person is called on the screen: the name, else the email. */
export function personName(person: Pick<Person, "name" | "email">): string {
  return person.name ?? person.email;
}

/** Who paid or made an entry, as words. Nobody recorded is "Not recorded"; the reader is "You"; someone no longer in the team is "Someone who left". */
export function payerName(people: Person[], id: string | null, me?: string): string {
  if (id === null) return "Not recorded";
  if (id === me) return "You";
  const person = people.find((item) => item.user_id === id);
  if (!person) return "Someone who left";
  return personName(person);
}

/** A category's kind, from the ledger's categories. Null when the category is not there. */
export function kindOf(categories: { id: string; kind: "spending" | "income" }[], id: string): "spending" | "income" | null {
  return categories.find((category) => category.id === id)?.kind ?? null;
}

/** A budget line in words: "₹1,200.00 of ₹2,000.00, ₹800.00 left". Over is said as "over". */
export function budgetWords(row: BudgetRow, currency: string, decimals: number): string {
  const money = (units: number) => moneyWords(units, currency, decimals);
  if (row.budget === null || row.left === null) return `Nothing set. Spent ${money(row.spent)}.`;
  const available = row.budget + row.carried;
  const rest = row.left >= 0 ? `${money(row.left)} left` : `${money(-row.left)} over`;
  return `${money(row.spent)} of ${money(available)}, ${rest}`;
}

/** What a budget line says beyond its figures, or null when nothing needs saying. */
export function budgetNote(row: BudgetRow): string | null {
  if (row.over) return "Over the budget.";
  if (row.near) return "Close to the budget.";
  return null;
}

/** The question before a budget is removed. A budget set for an earlier month says since when it holds. */
export function removeBudgetQuestion(row: BudgetRow, month: string): string {
  if (row.from !== null && row.from < month) return `This budget holds since ${monthWords(row.from)}. Removing it takes it away from every month since then.`;
  return "Removing it takes it away from this month and every month after it, until the next budget.";
}

/** The address, when it is one a link may open. Anything else is null. */
export function safeLink(address: string): string | null {
  try {
    return SAFE_LINK.includes(new URL(address).protocol) ? address : null;
  } catch {
    return null;
  }
}

/** A blank entry form for a day and a category. */
/** A blank entry. `paidBy` is the reader, so a new entry is paid by them unless it is changed. */
export function emptyForm(day: string, category: string, paidBy = ""): EntryForm {
  return { amount: "", what: "", category, day, paidBy, note: "", split: null, receipt: "" };
}

/** The form as the API takes it, or the sentence that says what is wrong. Kind comes from the category. */
export function formEntry(form: EntryForm, decimals: number, kind: "spending" | "income"): { entry: EntryIn } | { problem: string } {
  const amount = parseAmount(form.amount, decimals);
  if (amount === null) return { problem: `Type an amount above zero, with at most ${decimals} decimal places.` };
  if (form.what.trim() === "") return { problem: "Say what it was for." };
  if (form.category === "") return { problem: "Pick a category." };
  if (!/^\d{4}-\d{2}-\d{2}$/.test(form.day)) return { problem: "Pick a day." };
  return {
    entry: {
      kind,
      amount,
      day: form.day,
      category: form.category,
      what: form.what.trim(),
      note: form.note.trim() || null,
      paid_by: form.paidBy || null,
      receipt: form.receipt || null,
      split: form.split,
    },
  };
}

/** The form fields a read note fills. Only what the draft names is changed; the person still saves. */
export function draftPatch(draft: Draft, decimals: number): Partial<EntryForm> {
  const patch: Partial<EntryForm> = { what: draft.what, paidBy: draft.paid_by ?? "", split: draft.split };
  if (draft.amount !== null) patch.amount = amountText(draft.amount, decimals);
  if (draft.day !== null) patch.day = draft.day;
  if (draft.category !== null) patch.category = draft.category;
  return patch;
}

/** The fields that differ between two entries to send. Nothing is sent that is the same. */
export function changesOf(before: EntryIn, after: EntryIn): Partial<EntryIn> {
  const changed: Partial<EntryIn> = {};
  for (const key of Object.keys(after) as (keyof EntryIn)[]) {
    if (JSON.stringify(before[key] ?? null) !== JSON.stringify(after[key] ?? null)) Object.assign(changed, { [key]: after[key] });
  }
  return changed;
}

/**
 * The split the entry has now, as the form shows it: exact shares. Null when it is not split, or when a share
 * belongs to someone who left, since that split cannot be sent again.
 */
export function splitOf(shares: { user_id: string | null; amount: number }[]): Split | null {
  if (shares.length === 0 || shares.some((share) => share.user_id === null)) return null;
  return { mode: "exact", people: shares.map((share) => ({ user: share.user_id!, value: share.amount })) };
}

/** What is left to share of an amount, for a split by exact amounts: the amount less the shares. Null when the split is not exact. */
export function leftToShare(split: Split | null, units: number): number | null {
  if (split === null || split.mode !== "exact") return null;
  return units - split.people.reduce((sum, person) => sum + (person.value ?? 0), 0);
}

/** What is left to share in words, such as "₹50.00 still to share.", or that the shares add up. */
export function sharingWords(left: number, currency: string, decimals: number): string {
  if (left === 0) return "The shares add up to the whole amount.";
  if (left > 0) return `${moneyWords(left, currency, decimals)} still to share.`;
  return `${moneyWords(-left, currency, decimals)} too many to share.`;
}

/** An entry as the form starts from it. The receipt is kept unless the person attaches another one. */
export function formOf(entry: Entry, decimals: number): EntryForm {
  return { amount: amountText(entry.amount, decimals), what: entry.what, category: entry.category_id, day: entry.day, paidBy: entry.paid_by ?? "", note: entry.note ?? "", split: splitOf(entry.shares), receipt: entry.receipt_id ?? "" };
}

/** An entry as the API holds it, to compare a form with. */
export function entryIn(entry: Entry): EntryIn {
  return { kind: entry.kind, amount: entry.amount, day: entry.day, category: entry.category_id, what: entry.what, note: entry.note, paid_by: entry.paid_by, receipt: entry.receipt_id, split: splitOf(entry.shares) };
}

/** The bank file's columns as the person chooses them, as text: a column is its number, "" when none is chosen. */
export type BankMapping = { day: string; text: string; mode: "one" | "two"; amount: string; inn: string; out: string; order: "" | "dmy" | "mdy"; also: number[]; categories: Record<string, string>; spending: string; income: string };

/** The mapping a plan starts from. With no plan the person picks every column. */
export function mappingOf(plan: BankPlan | null): BankMapping {
  return {
    day: String(plan?.day ?? ""),
    text: String(plan?.text ?? ""),
    mode: plan?.amount === undefined || plan.amount === null ? "two" : "one",
    amount: String(plan?.amount ?? ""),
    inn: String(plan?.in ?? ""),
    out: String(plan?.out ?? ""),
    order: plan?.order ?? "",
    also: plan?.also ?? [],
    categories: plan?.categories ?? {},
    spending: plan?.spending_category ?? "",
    income: plan?.income_category ?? "",
  };
}

/** The mapping as the plan the file is read with, or the sentence that says which column is still to choose. */
export function planOf(mapping: BankMapping): { plan: BankPlan } | { problem: string } {
  if (mapping.day === "" || mapping.text === "") return { problem: "Pick the column of the days and the column of the text." };
  if (mapping.mode === "one" && mapping.amount === "") return { problem: "Pick the column of the amounts." };
  if (mapping.mode === "two" && (mapping.inn === "" || mapping.out === "")) return { problem: "Pick the money in and money out columns." };
  const plan: BankPlan = { day: Number(mapping.day), text: Number(mapping.text) };
  if (mapping.mode === "one") plan.amount = Number(mapping.amount);
  else Object.assign(plan, { in: Number(mapping.inn), out: Number(mapping.out) });
  if (mapping.order) plan.order = mapping.order;
  if (mapping.also.length > 0) plan.also = mapping.also;
  if (Object.keys(mapping.categories).length > 0) plan.categories = mapping.categories;
  if (mapping.spending) plan.spending_category = mapping.spending;
  if (mapping.income) plan.income_category = mapping.income;
  return { plan };
}

/** The ledger with its team and the team's people, or null when the person cannot see the ledger. */
export async function ledgerContext(id: string): Promise<{ ledger: LedgerOut; team: TeamSummary; people: Person[] } | null> {
  const ledger = await showLedger(id).catch((failure: unknown) => {
    if (failure instanceof ApiError && failure.status === 404) return null;
    throw failure;
  });
  if (!ledger) return null;
  const team = await api<Team>("GET", `/api/teams/${ledger.team_id}`);
  return { ledger, team, people: team.people };
}

/** Uploads a receipt: the file is sent, then finished. Returns the ready file's id, which a change of an entry takes. */
export async function sendReceipt(file: File, onProgress: (percent: number) => void, signal: AbortSignal): Promise<string> {
  const started = await api<{ file: { id: string }; upload: { url: string; headers: Record<string, string> } }>("POST", "/api/files", { name: file.name, size: file.size, type: file.type });
  await put(started.upload, file, onProgress, signal).catch(async (error: unknown) => {
    await request("DELETE", `/api/files/${started.file.id}`).catch(() => {});
    throw error;
  });
  await api("POST", `/api/files/${started.file.id}/finish`);
  return started.file.id;
}
