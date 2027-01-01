"use client";

import { useState, type FormEvent } from "react";
import { Talk } from "@/components/talk";
import { useSession } from "@/components/session";
import { addRepeat, type Split } from "@/lib/api";
import { parseAmount, todayText, type Ctx } from "@/lib/money";
import { SplitFields } from "./split-fields";

/** A new repeating entry: how often, from when, until when, and the entry it makes. Its kind comes from the category. */
export function RepeatForm({ ctx, onAdded }: { ctx: Ctx; onAdded: () => Promise<void> }) {
  const { fail } = useSession();
  const categories = ctx.ledger.categories.filter((category) => !category.archived);
  const [every, setEvery] = useState<"week" | "month" | "year">("month");
  const [from, setFrom] = useState(todayText());
  const [until, setUntil] = useState("");
  const [category, setCategory] = useState(categories[0]?.id ?? "");
  const [amount, setAmount] = useState("");
  const [what, setWhat] = useState("");
  const [paidBy, setPaidBy] = useState("");
  const [split, setSplit] = useState<Split | null>(null);
  const [busy, setBusy] = useState(false);
  const [news, setNews] = useState("");
  const [error, setError] = useState("");

  async function add(event: FormEvent) {
    event.preventDefault();
    const units = parseAmount(amount, ctx.ledger.decimals);
    if (units === null) return fault(`Type an amount above zero, with at most ${ctx.ledger.decimals} decimal places.`);
    if (what.trim() === "") return fault("Say what the entry is for.");
    const chosen = categories.find((item) => item.id === category);
    if (!chosen) return fault("Pick a category.");
    if (until !== "" && until < from) return fault("The last day is before the first day.");
    setBusy(true);
    setError("");
    setNews("");
    try {
      await addRepeat(ctx.ledger.id, {
        every,
        from,
        until: until || null,
        kind: chosen.kind,
        amount: units,
        category,
        what: what.trim(),
        paid_by: paidBy || null,
        split,
      });
      setNews(`Added the repeating entry for ${what.trim()}.`);
      setAmount("");
      setWhat("");
      setSplit(null);
      await onAdded();
    } catch (failure) {
      setError(fail(failure));
    } finally {
      setBusy(false);
    }
  }

  function fault(text: string) {
    setNews("");
    setError(text);
  }

  return (
    <form className="panel mt-6 flex max-w-xl flex-col gap-4" onSubmit={add} aria-label="Add a repeating entry">
      <h3 className="text-base">Add a repeating entry</h3>
      <label className="flex flex-col gap-1">
        How often
        <select className="input" disabled={busy} value={every} onChange={(event) => setEvery(event.target.value as "week" | "month" | "year")}>
          <option value="week">Every week</option>
          <option value="month">Every month</option>
          <option value="year">Every year</option>
        </select>
      </label>
      <label className="flex flex-col gap-1">
        First day
        <input type="date" className="input" required disabled={busy} value={from} onChange={(event) => setFrom(event.target.value)} />
      </label>
      <label className="flex flex-col gap-1">
        Last day (leave empty for none)
        <input type="date" className="input" disabled={busy} value={until} onChange={(event) => setUntil(event.target.value)} />
      </label>
      <label className="flex flex-col gap-1">
        Category
        <select className="input" disabled={busy} value={category} onChange={(event) => setCategory(event.target.value)}>
          {categories.map((item) => (
            <option key={item.id} value={item.id}>
              {item.title}
            </option>
          ))}
        </select>
      </label>
      <label className="flex flex-col gap-1">
        Amount
        <input className="input" inputMode="decimal" required disabled={busy} value={amount} onChange={(event) => setAmount(event.target.value)} />
      </label>
      <label className="flex flex-col gap-1">
        What
        <input className="input" required maxLength={200} disabled={busy} value={what} onChange={(event) => setWhat(event.target.value)} />
        <Talk />
      </label>
      <label className="flex flex-col gap-1">
        Who paid
        <select className="input" disabled={busy} value={paidBy} onChange={(event) => setPaidBy(event.target.value)}>
          <option value="">Nobody recorded</option>
          {ctx.people.map((person) => (
            <option key={person.user_id} value={person.user_id}>
              {person.name ?? "Team member"}
            </option>
          ))}
        </select>
      </label>
      <SplitFields value={split} onChange={setSplit} people={ctx.people} decimals={ctx.ledger.decimals} disabled={busy} />
      <button className="button self-start" disabled={busy}>
        Add the repeating entry
      </button>
      {news && <p role="status">{news}</p>}
      {error && <p role="alert">{error}</p>}
    </form>
  );
}
