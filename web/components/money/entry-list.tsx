"use client";

import { useEffect, useRef, useState } from "react";
import { Icon } from "@/components/icon";
import { useSession } from "@/components/session";
import { listEntries, type ApiError, type Entry, type EntryPage } from "@/lib/api";
import { categoryIcon, TILE } from "@/lib/money-icons";
import { dayShort, dayWords, entriesQuery, groupByDay, moneyWords, payerName, totalsOf, type Ctx, type EntryFilter } from "@/lib/money";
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

  // Focus goes to the heading once an entry is deleted. It is moved after the panel has closed, which would
  // otherwise send focus back to the deleted row.
  const deleted = useRef(false);
  useEffect(() => {
    if (openId !== null || !deleted.current) return;
    deleted.current = false;
    heading.current?.focus();
  }, [openId]);

  const shown = page?.entries.find((entry) => entry.id === openId);
  const filtered = Object.values(filter).some((value) => value);
  const money = (units: number) => moneyWords(units, ctx.ledger.currency, ctx.ledger.decimals);

  return (
    <section aria-labelledby="entries-heading" className="min-w-0 max-lg:pb-24">
      <h2 id="entries-heading" ref={heading} tabIndex={-1} className="text-base">
        Entries
      </h2>
      {/* On a phone the filters take one row and the count goes under them; on a computer the count sits beside them. */}
      <div className="mt-3 flex flex-wrap items-center gap-x-4 gap-y-2">
        <div className="min-w-0 flex-1 basis-full sm:basis-0">
          <EntryFilters ctx={ctx} filter={filter} onChange={setFilter} />
        </div>
        {page && (
          <p className="text-xs text-muted sm:shrink-0">
            {page.count} {page.count === 1 ? "entry" : "entries"}. Money out {money(page.totals.spending)}. Money in {money(page.totals.income)}.
          </p>
        )}
      </div>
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
          {page.count === 0 && <p className="mt-4">{filtered ? "No entries match these filters." : "No entries this month yet. Add one with New entry."}</p>}
          {groupByDay(page.entries).map((group) => {
            const totals = totalsOf(group.entries);
            return (
              <section key={group.day} aria-label={dayWords(group.day)} className="mt-5">
                <h3 className="flex flex-wrap justify-between gap-2 text-xs font-normal text-muted">
                  <span>{dayShort(group.day)}</span>
                  <span>
                    Out {money(totals.out)}
                    {totals.in > 0 ? `, in ${money(totals.in)}` : ""}
                  </span>
                </h3>
                <ul className="list mt-2">
                  {group.entries.map((entry) => {
                    const category = ctx.ledger.categories.find((item) => item.id === entry.category_id);
                    const words = [category?.title, payerName(ctx.people, entry.paid_by, ctx.me), STATE_WORDS[entry.state]].filter(Boolean).join(" · ");
                    return (
                      <li key={entry.id}>
                        <button
                          type="button"
                          className="flex min-h-11 w-full items-center gap-3 px-3 py-2 text-left transition-colors duration-150 hover:bg-border/40 motion-reduce:transition-none"
                          onClick={() => setOpenId(entry.id)}
                        >
                          <span className={`flex size-7 shrink-0 items-center justify-center rounded-md ${TILE[category?.colour ?? "grey"]}`}>
                            <Icon name={categoryIcon(category?.title ?? "")} />
                          </span>
                          <span className="min-w-0 flex-1">
                            <span className="block truncate">{entry.what}</span>
                            <span className="block truncate text-xs text-muted">{words}</span>
                          </span>
                          {entry.receipt_id && (
                            <>
                              <Icon name="receipt" className="size-4 text-muted" />
                              <span className="sr-only">Has a receipt.</span>
                            </>
                          )}
                          <span className={`shrink-0 ${entry.kind === "income" ? "text-accent" : ""}`}>
                            <span className="sr-only">{entry.kind === "spending" ? "Out" : "In"} </span>
                            {entry.kind === "income" ? "+" : ""}
                            {money(entry.amount)}
                          </span>
                        </button>
                      </li>
                    );
                  })}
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
            deleted.current = true;
            setOpenId(null);
            onChanged();
          }}
        />
      )}
    </section>
  );
}
