"use client";

import { useState, type FormEvent } from "react";
import { Talk } from "@/components/talk";
import { useSession } from "@/components/session";
import { addEntry } from "@/lib/api";
import { emptyForm, formEntry, kindOf, type Ctx, type EntryForm } from "@/lib/money";
import { DetailFields } from "./detail-fields";
import { WriteWords } from "./write-words";

const rememberKey = (ledger: string) => `money.last-category.${ledger}`;

/** The first thing on a phone: amount, what and category. The rest is behind "More". The last category is kept. */
export function QuickAdd({ ctx, day, onAdded }: { ctx: Ctx; day: string; onAdded: () => void }) {
  const { fail } = useSession();
  const open = ctx.ledger.categories.filter((category) => !category.archived);
  const [form, setForm] = useState<EntryForm>(() => {
    const saved = localStorage.getItem(rememberKey(ctx.ledger.id));
    const spending = open.find((category) => category.kind === "spending");
    return emptyForm(day, open.some((category) => category.id === saved) ? saved! : (spending?.id ?? ""));
  });
  const [attached, setAttached] = useState("");
  const [more, setMore] = useState(false);
  const [busy, setBusy] = useState(false);
  const [news, setNews] = useState("");
  const [error, setError] = useState("");

  const set = (patch: Partial<EntryForm>) => setForm((current) => ({ ...current, ...patch }));

  async function add(event: FormEvent) {
    event.preventDefault();
    const made = formEntry(form, ctx.ledger.decimals, kindOf(ctx.ledger.categories, form.category) ?? "spending");
    if ("problem" in made) {
      setNews("");
      setError(made.problem);
      return;
    }
    setBusy(true);
    setError("");
    setNews("");
    try {
      const entry = await addEntry(ctx.ledger.id, made.entry);
      localStorage.setItem(rememberKey(ctx.ledger.id), form.category);
      setNews(`Added ${entry.what}.`);
      setForm(emptyForm(form.day, form.category));
      setAttached("");
      onAdded();
    } catch (failure) {
      setError(fail(failure));
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="mt-6 flex max-w-md flex-col gap-4">
      <form className="panel flex flex-col gap-4" onSubmit={add} aria-label="Add an entry">
        <label className="flex flex-col gap-1">
          Amount
          <input className="input" inputMode="decimal" required value={form.amount} onChange={(event) => set({ amount: event.target.value })} />
        </label>
        <label className="flex flex-col gap-1">
          What
          <input className="input" required maxLength={200} value={form.what} onChange={(event) => set({ what: event.target.value })} />
          <Talk />
        </label>
        <label className="flex flex-col gap-1">
          Category
          <select className="input" required value={form.category} onChange={(event) => set({ category: event.target.value })}>
            <optgroup label="Spending">
              {open
                .filter((category) => category.kind === "spending")
                .map((category) => (
                  <option key={category.id} value={category.id}>
                    {category.title}
                  </option>
                ))}
            </optgroup>
            <optgroup label="Income">
              {open
                .filter((category) => category.kind === "income")
                .map((category) => (
                  <option key={category.id} value={category.id}>
                    {category.title}
                  </option>
                ))}
            </optgroup>
          </select>
        </label>
        <button type="button" className="button-quiet self-start" aria-expanded={more} aria-controls="quick-more" onClick={() => setMore(!more)}>
          {more ? "Less" : "More"}
        </button>
        {more && (
          <div id="quick-more">
            <DetailFields
              form={form}
              onChange={set}
              people={ctx.people}
              decimals={ctx.ledger.decimals}
              attached={attached}
              disabled={busy}
              onReceipt={async (id, name) => {
                set({ receipt: id });
                setAttached(name);
              }}
            />
          </div>
        )}
        <button className="button self-start" disabled={busy}>
          Add it
        </button>
        {news && <p role="status">{news}</p>}
        {error && <p role="alert">{error}</p>}
      </form>
      {ctx.ai && <WriteWords ledger={ctx.ledger.id} decimals={ctx.ledger.decimals} disabled={busy} onDraft={(patch) => set(patch)} />}
    </div>
  );
}
