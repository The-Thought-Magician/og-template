"use client";

import { useEffect, useRef, useState } from "react";
import { Empty } from "@/components/empty";
import { useSession } from "@/components/session";
import { listEntries, type ApiError, type Entry, type EntryPage } from "@/lib/api";
import { entriesQuery, moneyWords, type Ctx } from "@/lib/money";
import { ClaimRow } from "./claim-row";

type State = Exclude<Entry["state"], "ok">;
const TABS: { state: State; words: string }[] = [
  { state: "waiting", words: "Waiting" },
  { state: "approved", words: "Approved" },
  { state: "refused", words: "Refused" },
  { state: "paid", words: "Paid back" },
];

/** The claims to be paid back, by state. An owner approves, refuses with a reason, or marks them paid. */
export function Claims({ ctx }: { ctx: Ctx }) {
  const { fail } = useSession();
  const [state, setState] = useState<State>("waiting");
  const [page, setPage] = useState<EntryPage | null>(null);
  const heading = useRef<HTMLHeadingElement>(null);
  const [error, setError] = useState("");
  const [news, setNews] = useState("");
  const [version, setVersion] = useState(0);
  const [loading, setLoading] = useState(false);
  const money = (units: number) => moneyWords(units, ctx.ledger.currency, ctx.ledger.decimals);
  // Counts the lists asked for. A "Show more" answer to an earlier state is dropped, as a reply to a replaced list is.
  const listing = useRef(0);

  useEffect(() => {
    listing.current += 1;
    let stale = false;
    listEntries(ctx.ledger.id, entriesQuery({ state })).then(
      (answer) => {
        if (stale) return;
        setError("");
        setPage(answer);
      },
      (failure: ApiError) => {
        if (!stale) setError(fail(failure));
      },
    );
    return () => {
      stale = true;
    };
  }, [ctx.ledger.id, state, version, fail]);

  function showMore(current: EntryPage) {
    const listed = listing.current;
    setLoading(true);
    listEntries(ctx.ledger.id, entriesQuery({ state }, current.entries.length)).then(
      (answer) => {
        if (listed === listing.current) setPage({ entries: [...current.entries, ...answer.entries], count: answer.count, totals: answer.totals });
      },
      (failure: ApiError) => {
        if (listed === listing.current) setError(fail(failure));
      },
    ).finally(() => setLoading(false));
  }

  const owners = ctx.people.filter((person) => person.role === "owner").length;
  const canDecide = (entry: Entry) => ctx.writable && ctx.owner && !(entry.claimed_by === ctx.me && owners > 1);

  return (
    <section aria-labelledby="claims-heading" className="mt-6">
      <h2 id="claims-heading" ref={heading} tabIndex={-1} className="text-base">
        Claims
      </h2>
      <div className="mt-4 flex flex-wrap gap-2" role="group" aria-label="Claims by state">
        {TABS.map((tab) => (
          <button key={tab.state} type="button" className={tab.state === state ? "button" : "button-quiet"} aria-pressed={tab.state === state} onClick={() => setState(tab.state)}>
            {tab.words}
          </button>
        ))}
      </div>
      {news && (
        <p role="status" className="mt-4">
          {news}
        </p>
      )}
      {error && (
        <p role="alert" className="mt-4">
          {error}
        </p>
      )}
      {!page && !error && (
        <p role="status" className="mt-4">
          Loading
        </p>
      )}
      {page && (
        <>
          <p className="mt-4">
            {page.count} {page.count === 1 ? "claim" : "claims"} {TABS.find((tab) => tab.state === state)!.words.toLowerCase()}. {money(page.totals.spending)} in total.
          </p>
          {page.count === 0 ? (
            <div className="mt-4">
              <Empty icon="banknote" title="No claims here. To ask to be paid back, open an entry you paid and choose Pay me back." />
            </div>
          ) : (
            <ul className="list mt-2">
              {page.entries.map((entry) => (
                <ClaimRow
                  key={entry.id}
                  ctx={ctx}
                  entry={entry}
                  decidable={canDecide(entry)}
                  onDone={(message) => {
                    setNews(message);
                    setVersion((count) => count + 1);
                    // The claim leaves this state, so its button goes: focus moves to the heading.
                    heading.current?.focus();
                  }}
                />
              ))}
            </ul>
          )}
          {page.entries.length < page.count && (
            <button type="button" className="button-quiet mt-4" disabled={loading} onClick={() => showMore(page)}>
              Show more
            </button>
          )}
        </>
      )}
    </section>
  );
}
