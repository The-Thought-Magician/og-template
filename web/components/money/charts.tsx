"use client";

import { useEffect, useState } from "react";
import { useSession } from "@/components/session";
import { ledgerSummary, type ApiError, type Summary } from "@/lib/api";
import { monthOf, shiftMonth, todayText, type Ctx } from "@/lib/money";
import { CategoryPie } from "./category-pie";
import { ExportButton } from "./export-button";
import { MonthBars } from "./month-bars";

/** Money by month and by category over a period of months, each with its table of numbers, and the CSV of the period. */
export function Charts({ ctx }: { ctx: Ctx }) {
  const { fail } = useSession();
  const thisMonth = monthOf(todayText());
  const [from, setFrom] = useState(shiftMonth(thisMonth, -11));
  const [to, setTo] = useState(thisMonth);
  const [summary, setSummary] = useState<Summary | null>(null);
  const [error, setError] = useState("");
  const backwards = from > to;

  useEffect(() => {
    if (backwards) return;
    let stale = false;
    ledgerSummary(ctx.ledger.id, `from=${from}&to=${to}`).then(
      (answer) => {
        if (stale) return;
        setError("");
        setSummary(answer);
      },
      (failure: ApiError) => {
        if (!stale) setError(fail(failure));
      },
    );
    return () => {
      stale = true;
    };
  }, [ctx.ledger.id, from, to, backwards, fail]);

  return (
    <section aria-labelledby="charts-heading" className="mt-6">
      <h2 id="charts-heading" className="text-base">
        Charts
      </h2>
      <fieldset className="mt-4 flex flex-wrap gap-4">
        <legend>Period</legend>
        <label className="flex flex-col gap-1">
          From month
          <input type="month" className="input" value={from} onChange={(event) => setFrom(event.target.value)} />
        </label>
        <label className="flex flex-col gap-1">
          To month
          <input type="month" className="input" value={to} onChange={(event) => setTo(event.target.value)} />
        </label>
      </fieldset>
      {backwards && (
        <p role="alert" className="mt-4">
          The last month is before the first month.
        </p>
      )}
      {error && (
        <p role="alert" className="mt-4">
          {error}
        </p>
      )}
      {!backwards && !summary && !error && (
        <p role="status" className="mt-4">
          Loading
        </p>
      )}
      {!backwards && summary && (
        <>
          <MonthBars ctx={ctx} rows={summary.by_month} />
          <CategoryPie ctx={ctx} rows={summary.by_category} />
          <ExportButton ctx={ctx} from={from} to={to} />
        </>
      )}
    </section>
  );
}
