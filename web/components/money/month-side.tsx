"use client";

import Link from "next/link";
import { useEffect, useState } from "react";
import { useSession } from "@/components/session";
import { ledgerSummary, monthBudgets, type ApiError, type BudgetRow, type Summary } from "@/lib/api";
import { DOTS } from "@/lib/boards";
import { moneyWords, type Ctx } from "@/lib/money";

// The most categories the side lists. The full list is in Charts.
const SPENDING_SHOWN = 6;

// A budget row for a category that has a budget this month.
type Budgeted = BudgetRow & { budget: number };

const LINK = "inline-flex min-h-9 items-center text-sm text-muted underline decoration-1 underline-offset-4 hover:text-foreground pointer-coarse:min-h-11";

/** The side of the month: its budgets, and where its money went. Each has a link to its full section. Read again after each change. */
export function MonthSide({ ctx, month, version }: { ctx: Ctx; month: string; version: number }) {
  return (
    <div className="flex flex-col gap-8">
      <SideBudgets ctx={ctx} month={month} version={version} />
      <SideSpending ctx={ctx} month={month} version={version} />
    </div>
  );
}

/** The categories with a budget this month: what is spent of it, and a bar that turns red when it is over. */
function SideBudgets({ ctx, month, version }: { ctx: Ctx; month: string; version: number }) {
  const { fail } = useSession();
  const [rows, setRows] = useState<Budgeted[] | null>(null);
  const [error, setError] = useState("");
  const money = (units: number) => moneyWords(units, ctx.ledger.currency, ctx.ledger.decimals);

  useEffect(() => {
    monthBudgets(ctx.ledger.id, month).then(
      (answer) => {
        setError("");
        setRows(answer.rows.filter((row): row is Budgeted => row.budget !== null && !row.archived));
      },
      (failure: ApiError) => setError(fail(failure)),
    );
  }, [ctx.ledger.id, month, version, fail]);

  return (
    <section aria-labelledby="side-budgets">
      <div className="flex flex-wrap items-baseline justify-between gap-2">
        <h2 id="side-budgets" className="text-base font-medium">
          Budgets
        </h2>
        <Link href={`/money/${ctx.ledger.id}?show=budgets&month=${month}`} className={LINK}>
          All budgets
        </Link>
      </div>
      {error && (
        <p role="alert" className="mt-3 text-sm">
          {error}
        </p>
      )}
      {!rows && !error && (
        <p role="status" className="mt-3 text-sm">
          Loading
        </p>
      )}
      {rows && rows.length === 0 && <p className="mt-3 text-sm text-muted">No budgets set for this month.</p>}
      {rows && rows.length > 0 && (
        <ul className="mt-3 flex flex-col gap-3">
          {rows.map((row) => {
            const available = row.budget + row.carried;
            // How far over the budget the category is, or 0 when it is not over.
            const overBy = row.left !== null && row.left < 0 ? -row.left : 0;
            const percent = available > 0 ? Math.min(100, Math.round((row.spent * 100) / available)) : row.spent > 0 ? 100 : 0;
            return (
              <li key={row.category_id}>
                <div className="flex items-baseline justify-between gap-2 text-sm">
                  <span className="min-w-0 truncate">{row.title}</span>
                  {overBy > 0 ? (
                    <span className="shrink-0 text-danger">{money(overBy)} over</span>
                  ) : (
                    <span className="shrink-0 text-muted">
                      {money(row.spent)} of {money(available)}
                    </span>
                  )}
                </div>
                <div aria-hidden="true" className="mt-1.5 h-1 overflow-hidden rounded-full bg-border">
                  <div className={`h-full ${overBy > 0 ? "bg-danger" : "bg-accent"}`} style={{ width: `${percent}%` }} />
                </div>
              </li>
            );
          })}
        </ul>
      )}
    </section>
  );
}

/** The spending of the month by category, largest first, with a bar for each in its colour. */
function SideSpending({ ctx, month, version }: { ctx: Ctx; month: string; version: number }) {
  const { fail } = useSession();
  const [rows, setRows] = useState<Summary["by_category"] | null>(null);
  const [error, setError] = useState("");
  const money = (units: number) => moneyWords(units, ctx.ledger.currency, ctx.ledger.decimals);

  useEffect(() => {
    ledgerSummary(ctx.ledger.id, `from=${month}&to=${month}`).then(
      (answer) => {
        setError("");
        setRows(
          answer.by_category
            .filter((row) => row.kind === "spending" && row.total > 0)
            .sort((a, b) => b.total - a.total)
            .slice(0, SPENDING_SHOWN),
        );
      },
      (failure: ApiError) => setError(fail(failure)),
    );
  }, [ctx.ledger.id, month, version, fail]);

  const largest = rows?.[0]?.total ?? 0;

  return (
    <section aria-labelledby="side-spending">
      <div className="flex flex-wrap items-baseline justify-between gap-2">
        <h2 id="side-spending" className="text-base font-medium">
          Where it went
        </h2>
        <Link href={`/money/${ctx.ledger.id}?show=charts`} className={LINK}>
          All charts
        </Link>
      </div>
      {error && (
        <p role="alert" className="mt-3 text-sm">
          {error}
        </p>
      )}
      {!rows && !error && (
        <p role="status" className="mt-3 text-sm">
          Loading
        </p>
      )}
      {rows && rows.length === 0 && <p className="mt-3 text-sm text-muted">Nothing spent this month yet.</p>}
      {rows && rows.length > 0 && (
        <ul className="mt-3 flex flex-col gap-3">
          {rows.map((row) => {
            const colour = ctx.ledger.categories.find((category) => category.id === row.category_id)?.colour ?? "grey";
            return (
              <li key={row.category_id}>
                <div className="flex items-baseline justify-between gap-2 text-sm">
                  <span className="min-w-0 truncate">{row.title}</span>
                  <span className="shrink-0">{money(row.total)}</span>
                </div>
                <div aria-hidden="true" className="mt-1.5 h-1 overflow-hidden rounded-full bg-border">
                  <div className={`h-full ${DOTS[colour]}`} style={{ width: `${(row.total * 100) / largest}%` }} />
                </div>
              </li>
            );
          })}
        </ul>
      )}
    </section>
  );
}
