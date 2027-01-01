"use client";

import { useEffect, useRef, useState } from "react";
import { useSession } from "@/components/session";
import { listEntries, type ApiError, type Entry, type EntryPage } from "@/lib/api";
import { dayWords, entriesQuery, groupByDay, moneyWords, payerName, totalsOf, type Ctx, type EntryFilter } from "@/lib/money";
import { EntryDialog } from "./entry-dialog";
import { EntryFilters } from "./entry-filters";

const STATE_WORDS: Record<Entry["state"], string> = { ok: "", waiting: "Waiting for approval", approved: "Approved", refused: "Refused", paid: "Paid back" };

/** The entries of the month, grouped by day, with filters and "Show more". A row opens the entry. */
export function EntryList({ ctx, month, version, onChanged }: { ctx: Ctx; month: string; version: number; onChanged: () => void }) {
  const { fail } = useSession();
  const heading = useRef<HTMLHeadingElement>(null);
  const [filter, setFilter] = useState<EntryFilter>({});
  const [page, setPage] = useState<EntryPage | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [openId, setOpenId] = useState<string | null>(null);
  // Counts the lists asked for. A "Show more" answer to an earlier list is dropped, as a reply to a replaced list is.
  const listing = useRef(0);

  // A reply to a list that has been replaced by a newer one is dropped, so an old answer cannot overwrite the new one.
  useEffect(() => {
    listing.current += 1;
    let stale = false;
    listEntries(ctx.ledger.id, entriesQuery({ ...filter, month })).then(
      (answer) => {
        if (stale) return;
        setError("");
        setPage(answer);
      },
      (failure: ApiError) => {
        if (!stale) setError(fail(failure));
      },
    ).finally(() => {
      if (!stale) setLoading(false);
    });
    return () => {
      stale = true;
    };
  }, [ctx.ledger.id, month, version, filter, fail]);

  function showMore(current: EntryPage) {
    const listed = listing.current;
    setLoading(true);
    listEntries(ctx.ledger.id, entriesQuery({ ...filter, month }, current.entries.length)).then(
      (answer) => {
        if (listed !== listing.current) return;
        setError("");
        setPage({ entries: [...current.entries, ...answer.entries], count: answer.count, totals: answer.totals });
      },
      (failure: ApiError) => {
        if (listed === listing.current) setError(fail(failure));
      },
    ).finally(() => setLoading(false));
  }

  const shown = page?.entries.find((entry) => entry.id === openId);
  const filtered = Object.values(filter).some((value) => value);
  const money = (units: number) => moneyWords(units, ctx.ledger.currency, ctx.ledger.decimals);

  return (
    <section aria-labelledby="entries-heading" className="mt-6">
      <h2 id="entries-heading" ref={heading} tabIndex={-1}>
        Entries
      </h2>
      <EntryFilters ctx={ctx} filter={filter} onChange={setFilter} />
      {error && (
        <p role="alert" className="mt-4">
          {error}
        </p>
      )}
      {loading && !page && (
        <p role="status" className="mt-4">
          Loading entries
        </p>
      )}
      {page && (
        <>
          <p className="mt-4">
            {page.count} {page.count === 1 ? "entry" : "entries"}. Money out {money(page.totals.spending)}. Money in {money(page.totals.income)}.
          </p>
          {page.count === 0 && <p className="mt-4">{filtered ? "No entries match these filters." : "No entries this month yet. Add one above."}</p>}
          {groupByDay(page.entries).map((group) => {
            const totals = totalsOf(group.entries);
            return (
              <section key={group.day} aria-label={dayWords(group.day)} className="mt-6">
                <h3 className="flex flex-wrap justify-between gap-2 text-base">
                  <span>{dayWords(group.day)}</span>
                  <span className="text-sm font-normal text-muted">
                    Out {money(totals.out)}, in {money(totals.in)}
                  </span>
                </h3>
                <ul className="mt-2 divide-y divide-border">
                  {group.entries.map((entry) => (
                    <li key={entry.id}>
                      <button type="button" className="flex w-full flex-wrap items-center justify-between gap-2 py-3 text-left" onClick={() => setOpenId(entry.id)}>
                        <span>
                          <span className="block">{entry.what}</span>
                          <span className="block text-sm text-muted">
                            {ctx.ledger.categories.find((category) => category.id === entry.category_id)?.title ?? ""} · {payerName(ctx.people, entry.paid_by)}
                            {entry.receipt_id ? " · Has a receipt" : ""}
                          </span>
                          {STATE_WORDS[entry.state] && <span className="block text-sm">{STATE_WORDS[entry.state]}</span>}
                        </span>
                        <span className="tabular-nums">
                          {entry.kind === "spending" ? "Out" : "In"} {money(entry.amount)}
                        </span>
                      </button>
                    </li>
                  ))}
                </ul>
              </section>
            );
          })}
          {page.entries.length < page.count && (
            <button type="button" className="button-quiet mt-4" disabled={loading} onClick={() => showMore(page)}>
              Show more
            </button>
          )}
        </>
      )}
      {shown && (
        <EntryDialog
          ctx={ctx}
          entry={shown}
          onClose={() => setOpenId(null)}
          onChanged={onChanged}
          onDeleted={() => {
            setOpenId(null);
            heading.current?.focus();
            onChanged();
          }}
        />
      )}
    </section>
  );
}
