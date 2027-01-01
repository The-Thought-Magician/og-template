"use client";

import type { BankLook } from "@/lib/api";
import type { BankMapping, Ctx } from "@/lib/money";

/** The columns of the file: which one holds the days, the text and the amounts, the day order when it is not clear, and the categories for the rest. */
export function BankColumns({
  ctx,
  columns,
  mapping,
  needsOrder,
  busy,
  onChange,
  onLookAgain,
}: {
  ctx: Ctx;
  columns: BankLook["columns"];
  mapping: BankMapping;
  needsOrder: boolean;
  busy: boolean;
  onChange: (patch: Partial<BankMapping>) => void;
  onLookAgain: () => void;
}) {
  const column = (id: string, label: string, value: string, set: (value: string) => void) => (
    <label className="flex flex-col gap-1">
      {label}
      <select className="input" disabled={busy} value={value} onChange={(event) => set(event.target.value)}>
        <option value="">Choose a column</option>
        {columns.map((item, index) => (
          <option key={`${id}-${index}`} value={String(index)}>
            {item.title} ({item.samples[0] ?? "empty"})
          </option>
        ))}
      </select>
    </label>
  );
  const spending = ctx.ledger.categories.filter((category) => category.kind === "spending" && !category.archived);
  const income = ctx.ledger.categories.filter((category) => category.kind === "income" && !category.archived);

  return (
    <div className="flex flex-col gap-4">
      <h3 className="text-base">Columns</h3>
      {column("day", "Column of the days", mapping.day, (day) => onChange({ day }))}
      {column("text", "Column of the text", mapping.text, (text) => onChange({ text }))}
      <fieldset className="flex flex-col gap-2">
        <legend>How the money is shown</legend>
        <label className="flex items-center gap-2">
          <input type="radio" name="bank-amounts" checked={mapping.mode === "one"} disabled={busy} onChange={() => onChange({ mode: "one" })} />
          One amount column, where a minus is spending
        </label>
        <label className="flex items-center gap-2">
          <input type="radio" name="bank-amounts" checked={mapping.mode === "two"} disabled={busy} onChange={() => onChange({ mode: "two" })} />
          Money in and money out in two columns
        </label>
      </fieldset>
      {mapping.mode === "one" && column("amount", "Column of the amounts", mapping.amount, (amount) => onChange({ amount }))}
      {mapping.mode === "two" && column("in", "Column of money in", mapping.inn, (inn) => onChange({ inn }))}
      {mapping.mode === "two" && column("out", "Column of money out", mapping.out, (out) => onChange({ out }))}
      {needsOrder && (
        <label className="flex flex-col gap-1">
          Day order
          <select className="input" required disabled={busy} value={mapping.order} onChange={(event) => onChange({ order: event.target.value as "" | "dmy" | "mdy" })}>
            <option value="">Choose the order</option>
            <option value="dmy">Day first, such as 31/01/2027</option>
            <option value="mdy">Month first, such as 01/31/2027</option>
          </select>
        </label>
      )}
      <label className="flex flex-col gap-1">
        Category for spending without one
        <select className="input" disabled={busy} value={mapping.spending} onChange={(event) => onChange({ spending: event.target.value })}>
          <option value="">Other (the default)</option>
          {spending.map((category) => (
            <option key={category.id} value={category.id}>
              {category.title}
            </option>
          ))}
        </select>
      </label>
      <label className="flex flex-col gap-1">
        Category for income without one
        <select className="input" disabled={busy} value={mapping.income} onChange={(event) => onChange({ income: event.target.value })}>
          <option value="">Income (the default)</option>
          {income.map((category) => (
            <option key={category.id} value={category.id}>
              {category.title}
            </option>
          ))}
        </select>
      </label>
      <div>
        <button type="button" className="button-quiet" disabled={busy} onClick={onLookAgain}>
          Look at the file again
        </button>
      </div>
    </div>
  );
}
