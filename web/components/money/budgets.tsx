"use client";

import { useCallback, useEffect, useState } from "react";
import { useSession } from "@/components/session";
import { monthBudgets, type ApiError, type BudgetRow } from "@/lib/api";
import { type Ctx } from "@/lib/money";
import { BudgetLine } from "./budget-line";
import { MonthNav, useMonth } from "./month-nav";

/** The budgets of the month in the address: a bar for each spending category, and a form to set each one. */
export function Budgets({ ctx }: { ctx: Ctx }) {
  const month = useMonth();
  return (
    <>
      <MonthNav ledger={ctx.ledger.id} show="budgets" month={month} />
      <BudgetList key={month} ctx={ctx} month={month} />
    </>
  );
}

function BudgetList({ ctx, month }: { ctx: Ctx; month: string }) {
  const { fail } = useSession();
  const [rows, setRows] = useState<BudgetRow[] | null>(null);
  const [error, setError] = useState("");

  const load = useCallback(
    () =>
      monthBudgets(ctx.ledger.id, month).then(
        (answer) => {
          setError("");
          setRows(answer.rows);
        },
        (failure: ApiError) => setError(fail(failure)),
      ),
    [ctx.ledger.id, month, fail],
  );

  useEffect(() => {
    void load();
  }, [load]);

  return (
    <section aria-labelledby="budgets-heading" className="mt-6">
      {/* The month is on the switch above, so the heading does not repeat it. */}
      <h2 id="budgets-heading" className="text-base">
        Budgets
      </h2>
      <p className="mt-2 text-sm text-muted">A budget holds for its month, and until the next budget of the same category.</p>
      {error && (
        <p role="alert" className="mt-4">
          {error}
        </p>
      )}
      {!rows && !error && (
        <p role="status" className="mt-4">
          Loading
        </p>
      )}
      {rows && rows.length === 0 && <p className="mt-4">No spending categories yet. Add one in Settings.</p>}
      {rows && rows.length > 0 && (
        <ul className="list mt-4">
          {rows.map((row) => (
            <BudgetLine key={row.category_id} ctx={ctx} month={month} row={row} onSaved={load} />
          ))}
        </ul>
      )}
    </section>
  );
}
