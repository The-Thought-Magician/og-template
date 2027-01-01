"use client";

import { useEffect, useRef, useState } from "react";
import { Icon } from "@/components/icon";
import { useSession } from "@/components/session";
import { SidePanel } from "@/components/side-panel";
import { listEntries, openMonth, type ApiError, type EntryPage } from "@/lib/api";
import { entriesQuery, monthName, moneyWords, monthOf, shiftMonth, todayText, type Ctx } from "@/lib/money";
import { EntryList } from "./entry-list";
import { MonthNav, useMonth } from "./month-nav";
import { MonthSide } from "./month-side";
import { QuickAdd } from "./quick-add";

/** The month in the address: its figures, its entries, and the budgets and spending beside them. */
export function MonthSection({ ctx }: { ctx: Ctx }) {
  const month = useMonth();
  return <Month key={month} ctx={ctx} month={month} />;
}

/** One month. A member opens it once on the way in, which makes the repeating entries that have come; then it loads. */
function Month({ ctx, month }: { ctx: Ctx; month: string }) {
  const { fail } = useSession();
  const [ready, setReady] = useState(!ctx.writable);
  const [version, setVersion] = useState(0);
  const [news, setNews] = useState("");
  const [error, setError] = useState("");
  const [adding, setAdding] = useState(false);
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
      <MonthNav ledger={ctx.ledger.id} show="month" month={month}>
        {ready && ctx.writable && (
          // On a phone this is the round button above the bottom bar, so adding stays one tap away.
          <button
            type="button"
            className="button max-lg:fixed max-lg:right-4 max-lg:bottom-[calc(4.5rem+env(safe-area-inset-bottom))] max-lg:z-10 max-lg:size-14 max-lg:rounded-full max-lg:px-0"
            onClick={() => setAdding(true)}
          >
            <Icon name="plus" />
            <span className="max-lg:sr-only">New entry</span>
          </button>
        )}
      </MonthNav>
      {error && <p role="alert" className="mt-4">{error}</p>}
      {news && <p role="status" className="mt-4">{news}</p>}
      {!ready && <p role="status" className="mt-4">Loading</p>}
      {ready && (
        <>
          <Totals ctx={ctx} month={month} version={version} />
          {/* The room at the end is for the round button on a phone, so the last entry is not under it. */}
          <div className="mt-6 grid gap-8 max-lg:pb-24 lg:grid-cols-[minmax(0,1fr)_20rem]">
            <EntryList ctx={ctx} month={month} version={version} onChanged={bump} />
            <MonthSide ctx={ctx} month={month} version={version} />
          </div>
        </>
      )}
      <SidePanel title="New entry" open={adding} onClose={() => setAdding(false)}>
        <QuickAdd ctx={ctx} day={day} onAdded={bump} />
      </SidePanel>
    </>
  );
}

type Figures = { in: number; out: number };

/** Money in, money out and what is left of the month, each with its comparison to the month before. Read again after each change. */
function Totals({ ctx, month, version }: { ctx: Ctx; month: string; version: number }) {
  const { fail } = useSession();
  const [now, setNow] = useState<Figures | null>(null);
  // Null when the month before has no entries, so there is nothing to compare with.
  const [before, setBefore] = useState<Figures | null>(null);
  const [error, setError] = useState("");

  useEffect(() => {
    const earlier = shiftMonth(month, -1);
    Promise.all([listEntries(ctx.ledger.id, entriesQuery({ month }, 0, 1)), listEntries(ctx.ledger.id, entriesQuery({ month: earlier }, 0, 1))]).then(
      ([current, past]: [EntryPage, EntryPage]) => {
        setError("");
        setNow({ in: current.totals.income, out: current.totals.spending });
        setBefore(past.count > 0 ? { in: past.totals.income, out: past.totals.spending } : null);
      },
      (failure: ApiError) => setError(fail(failure)),
    );
  }, [ctx.ledger.id, month, version, fail]);

  if (error) return <p role="alert" className="mt-4">{error}</p>;
  if (!now) return <p role="status" className="mt-4">Loading totals</p>;
  const money = (units: number) => moneyWords(units, ctx.ledger.currency, ctx.ledger.decimals);
  const left = now.in - now.out;
  const name = monthName(shiftMonth(month, -1));
  const cells = [
    { label: "Money in", value: now.in, change: before ? now.in - before.in : null },
    { label: "Money out", value: now.out, change: before ? now.out - before.out : null },
    { label: left >= 0 ? "Left" : "Over", value: Math.abs(left), change: before ? left - (before.in - before.out) : null },
  ];

  return (
    <dl className="mt-5 flex flex-col divide-y divide-border rounded-lg border border-border sm:grid sm:grid-cols-3 sm:divide-x sm:divide-y-0">
      {cells.map((cell) => (
        <div key={cell.label} className="flex items-center justify-between gap-3 p-3 sm:flex-col sm:items-start sm:justify-start sm:gap-1 sm:p-4">
          <dt className="text-xs text-muted">{cell.label}</dt>
          <dd className="text-right sm:text-left">
            <span className="block text-xl">{money(cell.value)}</span>
            {cell.change !== null && (
              <span className="block text-xs text-muted">
                {cell.change === 0 ? `Same as ${name}` : `${money(Math.abs(cell.change))} ${cell.change > 0 ? "more" : "less"} than ${name}`}
              </span>
            )}
          </dd>
        </div>
      ))}
    </dl>
  );
}
