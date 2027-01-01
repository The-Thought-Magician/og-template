"use client";

import { useState, type FormEvent } from "react";
import { Talk } from "@/components/talk";
import { useSession } from "@/components/session";
import { changeEntry, type Entry, type EntryIn } from "@/lib/api";
import { changesOf, entryIn, formEntry, formOf, kindOf, leftToShare, parseAmount, payerName, sharingWords, type Ctx, type EntryForm } from "@/lib/money";
import { ReceiptField } from "./receipt-field";
import { SplitFields } from "./split-fields";

/**
 * The change form of an entry. Only the fields that changed are sent. A paid back amount, day and payer, and a
 * claim's payer, cannot change; a split cannot change while the entry is waiting, approved or paid.
 */
export function EntryEdit({ ctx, entry, busy, onBusy, onSaved }: { ctx: Ctx; entry: Entry; busy: boolean; onBusy: (busy: boolean) => void; onSaved: (message: string) => void }) {
  const { fail } = useSession();
  const [form, setForm] = useState<EntryForm>(() => formOf(entry, ctx.ledger.decimals));
  const [error, setError] = useState("");
  const categories = ctx.ledger.categories.filter((category) => !category.archived || category.id === entry.category_id);
  const amountLocked = entry.state === "paid";
  const payerLocked = entry.state !== "ok" && entry.state !== "refused";
  const splitOpen = !payerLocked;

  const set = (patch: Partial<EntryForm>) => setForm((current) => ({ ...current, ...patch }));
  const typedUnits = parseAmount(form.amount, ctx.ledger.decimals);
  const left = typedUnits === null ? null : leftToShare(form.split, typedUnits);

  async function apply(changes: Partial<EntryIn>, done: string) {
    onBusy(true);
    try {
      await changeEntry(entry.id, changes);
      onSaved(done);
    } finally {
      onBusy(false);
    }
  }

  async function save(event: FormEvent) {
    event.preventDefault();
    const made = formEntry(form, ctx.ledger.decimals, kindOf(ctx.ledger.categories, form.category) ?? entry.kind);
    if ("problem" in made) {
      setError(made.problem);
      return;
    }
    if (left !== null && left !== 0) {
      setError("Make the shares add up to the whole amount first.");
      return;
    }
    // The shares must add up to the amount, so an amount change sends the split with it.
    const changes = changesOf(entryIn(entry), made.entry);
    if ("amount" in changes && form.split !== null) changes.split = form.split;
    if (Object.keys(changes).length === 0) {
      setError("");
      onSaved("Nothing has changed.");
      return;
    }
    setError("");
    try {
      await apply(changes, "Saved the changes.");
    } catch (failure) {
      setError(fail(failure));
    }
  }

  return (
    <form className="flex flex-col gap-4" onSubmit={save} aria-label="Change the entry">
      <h3 className="text-base">Change it</h3>
      <label className="flex flex-col gap-1">
        Amount
        <input className="input" inputMode="decimal" required disabled={busy || amountLocked} value={form.amount} onChange={(event) => set({ amount: event.target.value })} />
      </label>
      <label className="flex flex-col gap-1">
        What
        <input className="input" required maxLength={200} disabled={busy} value={form.what} onChange={(event) => set({ what: event.target.value })} />
        <Talk />
      </label>
      <label className="flex flex-col gap-1">
        Category
        <select className="input" disabled={busy} value={form.category} onChange={(event) => set({ category: event.target.value })}>
          {categories.map((category) => (
            <option key={category.id} value={category.id}>
              {category.title}
            </option>
          ))}
        </select>
      </label>
      <label className="flex flex-col gap-1">
        Day
        <input type="date" className="input" required disabled={busy || amountLocked} value={form.day} onChange={(event) => set({ day: event.target.value })} />
      </label>
      <label className="flex flex-col gap-1">
        Who paid
        <select className="input" disabled={busy || payerLocked} value={form.paidBy} onChange={(event) => set({ paidBy: event.target.value })}>
          <option value="">Nobody recorded</option>
          {ctx.people.map((person) => (
            <option key={person.user_id} value={person.user_id}>
              {payerName(ctx.people, person.user_id, ctx.me)}
            </option>
          ))}
        </select>
      </label>
      <label className="flex flex-col gap-1">
        Note
        <textarea className="input" rows={2} maxLength={20000} disabled={busy} value={form.note} onChange={(event) => set({ note: event.target.value })} />
        <Talk />
      </label>
      {splitOpen ? (
        <>
          <SplitFields value={form.split} onChange={(split) => set({ split })} people={ctx.people} decimals={ctx.ledger.decimals} disabled={busy} />
          {left !== null && <p className="text-sm">{sharingWords(left, ctx.ledger.currency, ctx.ledger.decimals)}</p>}
        </>
      ) : (
        <p className="text-sm text-muted">The split cannot be changed while the entry is waiting, approved or paid.</p>
      )}
      <ReceiptField
        label="Attach a receipt"
        attached={entry.receipt_id ? "a receipt" : ""}
        disabled={busy}
        onReady={async (id) => {
          set({ receipt: id });
          await apply({ receipt: id }, "Attached the receipt.");
        }}
      />
      {error && <p role="alert">{error}</p>}
      <button className="button self-start" disabled={busy}>
        Save the changes
      </button>
    </form>
  );
}
