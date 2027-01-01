"use client";

import { useEffect, useRef, useState } from "react";
import { useSession } from "@/components/session";
import { listEntries, openMonth, type ApiError } from "@/lib/api";
import { entriesQuery, moneyWords, monthOf, todayText, type Ctx } from "@/lib/money";
import { EntryList } from "./entry-list";
import { MonthNav, useMonth } from "./month-nav";
import { QuickAdd } from "./quick-add";

/** The month in the address: its totals, a quick add, and the entries of the month. */
export function MonthSection({ ctx }: { ctx: Ctx }) {
  const month = useMonth();
  return (
    <>
      <MonthNav ledger={ctx.ledger.id} show="month" month={month} />
      <Month key={month} ctx={ctx} month={month} />
    </>
  );
}

/** One month. A member opens it once on the way in, which makes the repeating entries that have come; then it loads. */
function Month({ ctx, month }: { ctx: Ctx; month: string }) {
  const { fail } = useSession();
  const [ready, setReady] = useState(!ctx.writable);
  const [version, setVersion] = useState(0);
  const [news, setNews] = useState("");
  const [error, setError] = useState("");
  // Opened once per mount: a development double run of the effect does not make the repeats twice.
  const opened = useRef(false);

  useEffect(() => {
    if (!ctx.writable || opened.current) return;
    opened.current = true;
    openMonth(ctx.ledger.id, month)
      .then(
        ({ made }) => setNews(made > 0 ? `Made ${made} repeating ${made === 1 ? "entry" : "entries"} for this month.` : ""),
        (failure: ApiError) => setError(fail(failure)),
      )
      .finally(() => setReady(true));
  }, [ctx.ledger.id, ctx.writable, month, fail]);

  const bump = () => setVersion((count) => count + 1);
  const today = todayText();
  const day = monthOf(today) === month ? today : `${month}-01`;

  return (
    <>
      {error && <p role="alert" className="mt-4">{error}</p>}
      {news && <p role="status" className="mt-4">{news}</p>}
      {!ready && <p role="status" className="mt-4">Loading</p>}
      {ready && (
        <>
          {ctx.writable && <QuickAdd ctx={ctx} day={day} onAdded={bump} />}
          <Totals ctx={ctx} month={month} version={version} />
          <EntryList ctx={ctx} month={month} version={version} onChanged={bump} />
        </>
      )}
    </>
  );
}

/** Money in, money out and what is left of the month, in words. Read again after each change. */
function Totals({ ctx, month, version }: { ctx: Ctx; month: string; version: number }) {
  const { fail } = useSession();
  const [totals, setTotals] = useState<{ in: number; out: number } | null>(null);
  const [error, setError] = useState("");

  useEffect(() => {
    listEntries(ctx.ledger.id, entriesQuery({ month }, 0, 1)).then(
      (page) => {
        setError("");
        setTotals({ in: page.totals.income, out: page.totals.spending });
      },
      (failure: ApiError) => setError(fail(failure)),
    );
  }, [ctx.ledger.id, month, version, fail]);

  if (error) return <p role="alert" className="mt-4">{error}</p>;
  if (!totals) return <p role="status" className="mt-4">Loading totals</p>;
  const money = (units: number) => moneyWords(units, ctx.ledger.currency, ctx.ledger.decimals);
  const left = totals.in - totals.out;
  return (
    <dl className="mt-4 grid max-w-md grid-cols-3 gap-3">
      <div>
        <dt className="text-sm text-muted">Money in</dt>
        <dd className="tabular-nums">{money(totals.in)}</dd>
      </div>
      <div>
        <dt className="text-sm text-muted">Money out</dt>
        <dd className="tabular-nums">{money(totals.out)}</dd>
      </div>
      <div>
        <dt className="text-sm text-muted">{left >= 0 ? "Left" : "Over"}</dt>
        <dd className="tabular-nums">{money(Math.abs(left))}</dd>
      </div>
    </dl>
  );
}
