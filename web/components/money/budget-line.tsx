"use client";

import { useEffect, useRef, useState, type FormEvent } from "react";
import { flushSync } from "react-dom";
import { Ask } from "@/components/ask";
import { useSession } from "@/components/session";
import { deleteBudget, setBudget, type BudgetRow } from "@/lib/api";
import { amountText, budgetNote, budgetWords, parseAmount, removeBudgetQuestion, type Ctx } from "@/lib/money";

/** One category's budget: its words and bar, a button that opens the form for this line only, and a removal that asks first. */
export function BudgetLine({ ctx, month, row, onSaved }: { ctx: Ctx; month: string; row: BudgetRow; onSaved: () => Promise<void> }) {
  const { fail } = useSession();
  const decimals = ctx.ledger.decimals;
  const words = budgetWords(row, ctx.ledger.currency, decimals);
  const note = budgetNote(row);
  const available = (row.budget ?? 0) + row.carried;
  const percent = available > 0 ? Math.min(100, Math.round((row.spent * 100) / available)) : row.spent > 0 ? 100 : 0;
  const [editing, setEditing] = useState(false);
  const [amount, setAmount] = useState("");
  const [carry, setCarry] = useState(false);
  const [busy, setBusy] = useState(false);
  const [news, setNews] = useState("");
  const [error, setError] = useState("");
  const amountBox = useRef<HTMLInputElement>(null);
  const changeButton = useRef<HTMLButtonElement>(null);
  const wasEditing = useRef(false);
  const canSet = ctx.writable && !row.archived;
  const budgetId = row.budget_id;

  // Focus goes into the form when it opens, and back to its button when it closes.
  useEffect(() => {
    if (editing) amountBox.current?.focus();
    else if (wasEditing.current) changeButton.current?.focus();
    wasEditing.current = editing;
  }, [editing]);

  // The form starts from what is saved now, so a form that was cancelled does not keep a typed amount.
  function open() {
    setAmount(row.budget === null ? "" : amountText(row.budget, decimals));
    setCarry(row.carry_over ?? false);
    setError("");
    setNews("");
    setEditing(true);
  }

  async function remove(budget: string) {
    setBusy(true);
    setError("");
    setNews("");
    try {
      await deleteBudget(budget);
      setNews(`Removed the budget for ${row.title}.`);
      await onSaved();
      // The button is off until the removal ends, and a disabled button cannot take focus.
      flushSync(() => setBusy(false));
      changeButton.current?.focus();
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
      flushSync(() => {
        setBusy(false);
        setEditing(false);
      });
      setNews(`Saved the budget for ${row.title}.`);
      await onSaved();
    } catch (failure) {
      setError(fail(failure));
      setBusy(false);
    }
  }

  return (
    // One row: the name, bar and figures on the left; Change and Remove on the right, under them on a phone.
    <li className="px-3 py-3">
      <div className="flex flex-wrap items-start justify-between gap-x-4 gap-y-2">
        <div className="flex min-w-0 flex-1 basis-64 flex-col gap-1.5">
          <h3 className="flex flex-wrap items-center gap-2 text-sm font-medium">
            {row.title}
            {row.archived && <span className="font-normal text-muted">Archived</span>}
          </h3>
          {row.budget !== null && (
            <div role="img" aria-label={words} className="h-1 w-full max-w-md overflow-hidden rounded-full bg-border">
              <div className={`h-full ${row.over ? "bg-danger" : "bg-accent"}`} style={{ width: `${percent}%` }} />
            </div>
          )}
          <p className="text-sm">{words}</p>
          {note && <p className="text-xs text-muted">{note}</p>}
        </div>
        {canSet && !editing && (
          <div className="flex max-w-md shrink-0 flex-wrap items-start justify-end gap-1">
            <button
              ref={changeButton}
              type="button"
              className="button-plain"
              aria-label={`${row.budget === null ? "Set a budget" : "Change the budget"} for ${row.title}`}
              disabled={busy}
              onClick={open}
            >
              {row.budget === null ? "Set a budget" : "Change"}
            </button>
            {budgetId !== null && (
              <Ask
                label="Remove this budget"
                name={`Remove this budget for ${row.title}`}
                question={removeBudgetQuestion(row, month)}
                yes="Remove it"
                no="Keep it"
                disabled={busy}
                onYes={() => remove(budgetId)}
                plain
              />
            )}
          </div>
        )}
      </div>
      {canSet && editing && (
        <form className="mt-3 flex flex-wrap items-end gap-3" onSubmit={save} aria-label={`Set the budget for ${row.title}`}>
          <label className="flex flex-col gap-1">
            Budget for {row.title}
            <input ref={amountBox} className="input w-40" inputMode="decimal" required disabled={busy} value={amount} onChange={(event) => setAmount(event.target.value)} />
          </label>
          <label className="flex items-center gap-2">
            <input type="checkbox" disabled={busy} checked={carry} onChange={(event) => setCarry(event.target.checked)} />
            Carry money over from earlier months
          </label>
          <button className="button" disabled={busy}>
            Save the budget
          </button>
          <button type="button" className="button-plain" disabled={busy} onClick={() => setEditing(false)}>
            Cancel
          </button>
        </form>
      )}
      {news && <p role="status" className="mt-2 text-sm">{news}</p>}
      {error && <p role="alert" className="mt-2 text-sm">{error}</p>}
    </li>
  );
}
