"use client";

import type { BankLook } from "@/lib/api";
import type { BankMapping, Ctx } from "@/lib/money";

const STATUS = { new: "New", already_here: "Already here", invalid: "Not valid" } as const;

/** The lines of the file with their status. Lines already here are left out unless ticked; each line taken has its category. */
export function BankLines({ ctx, look, mapping, busy, onChange }: { ctx: Ctx; look: BankLook; mapping: BankMapping; busy: boolean; onChange: (patch: Partial<BankMapping>) => void }) {
  const money = (text: string | null) => text ?? "";
  const toggle = (row: number, on: boolean) => onChange({ also: on ? [...mapping.also, row] : mapping.also.filter((item) => item !== row) });
  const choose = (row: number, category: string) => {
    const next = { ...mapping.categories };
    if (category) next[String(row)] = category;
    else delete next[String(row)];
    onChange({ categories: next });
  };

  return (
    <div className="flex flex-col gap-3">
      <h3 className="text-base">Lines</h3>
      {look.rows > look.lines.length && (
        <p className="text-sm text-muted">
          Only the first {look.lines.length} lines are shown. The counts are for all {look.rows} rows.
        </p>
      )}
      <div className="wide overflow-x-auto">
        <table className="w-full text-sm">
          <caption className="sr-only">Lines of the file</caption>
          <thead>
            <tr className="text-left">
              <th scope="col" className="py-2 pr-3">Row</th>
              <th scope="col" className="py-2 pr-3">Day</th>
              <th scope="col" className="py-2 pr-3">What</th>
              <th scope="col" className="py-2 pr-3">Amount</th>
              <th scope="col" className="py-2 pr-3">Status</th>
              <th scope="col" className="py-2 pr-3">Category</th>
              <th scope="col" className="py-2">Take it</th>
            </tr>
          </thead>
          <tbody>
            {look.lines.map((line) => {
              const options = ctx.ledger.categories.filter((category) => !category.archived && category.kind === line.kind);
              const chosen = mapping.categories[String(line.row)] ?? line.category ?? "";
              const taken = line.status === "new" || mapping.also.includes(line.row);
              return (
                <tr key={line.row} className="border-t border-border align-top">
                  <td className="py-2 pr-3">{line.row + 1}</td>
                  <td className="py-2 pr-3">{line.day ?? ""}</td>
                  <td className="py-2 pr-3">{line.what}</td>
                  <td className="py-2 pr-3 tabular-nums">{money(line.amount)}</td>
                  <td className="py-2 pr-3">
                    {line.status === "invalid" ? `Not valid. ${line.problem ?? ""}` : STATUS[line.status]}
                  </td>
                  <td className="py-2 pr-3">
                    {line.status !== "invalid" && line.kind && taken && (
                      <>
                        <label className="sr-only" htmlFor={`bank-category-${line.row}`}>
                          Category of row {line.row + 1}
                        </label>
                        <select id={`bank-category-${line.row}`} className="input" disabled={busy} value={chosen} onChange={(event) => choose(line.row, event.target.value)}>
                          <option value="">{line.kind === "income" ? "Income (the default)" : "Other (the default)"}</option>
                          {options.map((category) => (
                            <option key={category.id} value={category.id}>
                              {category.title}
                            </option>
                          ))}
                        </select>
                      </>
                    )}
                  </td>
                  <td className="py-2">
                    {line.status === "already_here" && (
                      <label className="flex items-center gap-2">
                        <input type="checkbox" disabled={busy} checked={mapping.also.includes(line.row)} onChange={(event) => toggle(line.row, event.target.checked)} />
                        Take it anyway
                      </label>
                    )}
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
    </div>
  );
}
