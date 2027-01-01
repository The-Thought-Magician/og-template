"use client";

import { useRef, useState, type FormEvent } from "react";
import { flushSync } from "react-dom";
import { Ask } from "@/components/ask";
import { useSession } from "@/components/session";
import { deleteBudget, setBudget, type BudgetRow } from "@/lib/api";
import { amountText, budgetNote, budgetWords, parseAmount, removeBudgetQuestion, type Ctx } from "@/lib/money";

/** One category's budget: its bar, what it says in words, and a form to set it when the person may. */
export function BudgetLine({ ctx, month, row, onSaved }: { ctx: Ctx; month: string; row: BudgetRow; onSaved: () => Promise<void> }) {
  const { fail } = useSession();
  const decimals = ctx.ledger.decimals;
  const words = budgetWords(row, ctx.ledger.currency, decimals);
  const note = budgetNote(row);
  const available = (row.budget ?? 0) + row.carried;
  const percent = available > 0 ? Math.min(100, Math.round((row.spent * 100) / available)) : row.spent > 0 ? 100 : 0;
  const [amount, setAmount] = useState(row.budget === null ? "" : amountText(row.budget, decimals));
  const [carry, setCarry] = useState(row.carry_over ?? false);
  const [busy, setBusy] = useState(false);
  const [news, setNews] = useState("");
  const [error, setError] = useState("");
  const amountBox = useRef<HTMLInputElement>(null);
  const canSet = ctx.writable && !row.archived;
  const budgetId = row.budget_id;

  async function remove(budget: string) {
    setBusy(true);
    setError("");
    setNews("");
    try {
      await deleteBudget(budget);
      setAmount("");
      setCarry(false);
      setNews(`Removed the budget for ${row.title}.`);
      await onSaved();
      // The amount box is disabled until the save ends, and a disabled box cannot take focus.
      flushSync(() => setBusy(false));
      amountBox.current?.focus();
    } catch (failure) {
      setError(fail(failure));
      setBusy(false);
    }
  }

  async function save(event: FormEvent) {
    event.preventDefault();
    const units = parseAmount(amount, decimals);
    if (units === null) {
      setNews("");
      setError("Type an amount above zero, such as 2000.");
      return;
    }
    setBusy(true);
    setError("");
    setNews("");
    try {
      await setBudget(ctx.ledger.id, { category: row.category_id, month, amount: units, carry_over: carry });
      setNews(`Saved the budget for ${row.title}.`);
      await onSaved();
    } catch (failure) {
      setError(fail(failure));
    } finally {
      setBusy(false);
    }
  }

  return (
    <li className="flex flex-col gap-3 py-4">
      <h3 className="flex flex-wrap items-center gap-2 text-base">
        {row.title}
        {row.archived && <span className="text-sm font-normal text-muted">Archived</span>}
      </h3>
      {row.budget !== null && (
        <div role="img" aria-label={words} className="h-3 w-full max-w-md overflow-hidden rounded-full bg-border">
          <div className={`h-full ${row.over ? "bg-danger" : "bg-accent"}`} style={{ width: `${percent}%` }} />
        </div>
      )}
      <p className="tabular-nums">{words}</p>
      {note && <p>{note}</p>}
      {canSet && (
        <form className="flex flex-wrap items-end gap-3" onSubmit={save} aria-label={`Set the budget for ${row.title}`}>
          <label className="flex flex-col gap-1">
            Budget for {row.title}
            <input ref={amountBox} className="input w-40" inputMode="decimal" required disabled={busy} value={amount} onChange={(event) => setAmount(event.target.value)} />
          </label>
          <label className="flex items-center gap-2">
            <input type="checkbox" disabled={busy} checked={carry} onChange={(event) => setCarry(event.target.checked)} />
            Carry money over from earlier months
          </label>
          <button className="button-quiet" disabled={busy}>
            Save the budget
          </button>
        </form>
      )}
      {canSet && budgetId !== null && (
        <Ask
          label="Remove this budget"
          name={`Remove this budget for ${row.title}`}
          question={removeBudgetQuestion(row, month)}
          yes="Remove it"
          no="Keep it"
          disabled={busy}
          onYes={() => remove(budgetId)}
        />
      )}
      {news && <p role="status">{news}</p>}
      {error && <p role="alert">{error}</p>}
    </li>
  );
}
