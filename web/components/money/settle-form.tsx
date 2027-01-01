"use client";

import { useEffect, useRef, useState, type FormEvent } from "react";
import { useSession } from "@/components/session";
import { settleUp } from "@/lib/api";
import { amountText, parseAmount, todayText, type Ctx } from "@/lib/money";

export type Start = { from_user: string; to_user: string; amount: number };

/** A payment between two people, with the amount filled in. Recording it changes the balances only. */
export function SettleForm({ ctx, start, onDone }: { ctx: Ctx; start: Start; onDone: (message: string) => Promise<void> }) {
  const { fail } = useSession();
  const [from, setFrom] = useState(start.from_user);
  const [to, setTo] = useState(start.to_user);
  const [amount, setAmount] = useState(amountText(start.amount, ctx.ledger.decimals));
  const [day, setDay] = useState(todayText());
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const first = useRef<HTMLSelectElement>(null);

  // Focus goes into the form when it opens, at its first field.
  useEffect(() => {
    first.current?.focus();
  }, []);

  async function settle(event: FormEvent) {
    event.preventDefault();
    if (from === to) {
      setError("Pick two different people.");
      return;
    }
    const units = parseAmount(amount, ctx.ledger.decimals);
    if (units === null) {
      setError(`Type an amount above zero, with at most ${ctx.ledger.decimals} decimal places.`);
      return;
    }
    setBusy(true);
    setError("");
    try {
      await settleUp(ctx.ledger.id, { from_user: from, to_user: to, amount: units, day });
      await onDone("Recorded the payment.");
    } catch (failure) {
      setError(fail(failure));
      setBusy(false);
    }
  }

  const name = (id: string) => ctx.people.find((person) => person.user_id === id)?.name ?? "Team member";

  return (
    <form className="panel mt-6 flex max-w-md flex-col gap-4" onSubmit={settle} aria-label="Settle up">
      <h3 className="text-base">Settle up</h3>
      <label className="flex flex-col gap-1">
        From
        <select ref={first} className="input" disabled={busy} value={from} onChange={(event) => setFrom(event.target.value)}>
          {ctx.people.map((person) => (
            <option key={person.user_id} value={person.user_id}>
              {name(person.user_id)}
            </option>
          ))}
        </select>
      </label>
      <label className="flex flex-col gap-1">
        To
        <select className="input" disabled={busy} value={to} onChange={(event) => setTo(event.target.value)}>
          {ctx.people.map((person) => (
            <option key={person.user_id} value={person.user_id}>
              {name(person.user_id)}
            </option>
          ))}
        </select>
      </label>
      <label className="flex flex-col gap-1">
        Amount
        <input className="input" inputMode="decimal" required disabled={busy} value={amount} onChange={(event) => setAmount(event.target.value)} />
      </label>
      <label className="flex flex-col gap-1">
        Day
        <input type="date" className="input" required disabled={busy} value={day} onChange={(event) => setDay(event.target.value)} />
      </label>
      <button className="button self-start" disabled={busy}>
        Record the payment
      </button>
      {error && <p role="alert">{error}</p>}
    </form>
  );
}
