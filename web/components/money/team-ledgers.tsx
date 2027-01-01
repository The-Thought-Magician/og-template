"use client";

import Link from "next/link";
import { useCallback, useEffect, useState } from "react";
import { Icon } from "@/components/icon";
import { useSession } from "@/components/session";
import { SidePanel } from "@/components/side-panel";
import { changeLedger, listLedgers, type ApiError, type LedgerSummary, type TeamSummary } from "@/lib/api";
import { NewLedger } from "./new-ledger";

/** One team's ledgers as a list, its archived ones behind a button, and "New ledger" in a panel. A failure stays in this team. */
export function TeamLedgers({ team }: { team: TeamSummary }) {
  const { fail } = useSession();
  const [ledgers, setLedgers] = useState<LedgerSummary[] | null>(null);
  const [archivedShown, setArchivedShown] = useState(false);
  const [error, setError] = useState("");
  const [news, setNews] = useState("");
  const [busy, setBusy] = useState(false);
  const [adding, setAdding] = useState(false);
  const member = team.role !== "viewer";

  const load = useCallback(() => listLedgers(team.id).then(setLedgers, (failure: ApiError) => setError(fail(failure))), [team.id, fail]);

  useEffect(() => {
    void load();
  }, [load]);

  async function bringBack(ledger: LedgerSummary) {
    setBusy(true);
    setError("");
    setNews("");
    try {
      await changeLedger(ledger.id, { archived: false });
      setNews(`Brought back ${ledger.title}.`);
    } catch (failure) {
      setError(fail(failure));
    }
    await load();
    setBusy(false);
  }

  const all = ledgers ?? [];
  const active = all.filter((ledger) => !ledger.archived);
  const archived = all.filter((ledger) => ledger.archived);

  return (
    <section aria-label={team.name} className="mt-10">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <h2 className="text-base">{team.name}</h2>
        {member && ledgers && (
          <button type="button" className="button" onClick={() => setAdding(true)}>
            <Icon name="plus" />
            New ledger
          </button>
        )}
      </div>
      {error && (
        <p role="alert" className="mt-2">
          {error}
        </p>
      )}
      {news && (
        <p role="status" className="mt-2">
          {news}
        </p>
      )}
      {!ledgers && !error && (
        <p role="status" className="mt-2">
          Loading
        </p>
      )}
      {ledgers && (
        <>
          {active.length === 0 && <p className="mt-3">{member ? "No ledgers yet. Make one with New ledger." : "No ledgers yet."}</p>}
          <ul className="list mt-3">
            {active.map((ledger) => (
              <li key={ledger.id}>
                <Link href={`/money/${ledger.id}`} className="list-row">
                  <span className="min-w-0 flex-1 truncate font-medium">{ledger.title}</span>
                  <span className="text-xs text-muted">{ledger.currency}</span>
                </Link>
              </li>
            ))}
          </ul>
          {archived.length > 0 && (
            <>
              <button className="button-quiet mt-4" onClick={() => setArchivedShown(!archivedShown)}>
                {archivedShown ? "Hide archived ledgers" : "Show archived ledgers"}
              </button>
              {archivedShown && (
                <ul className="list mt-2">
                  {archived.map((ledger) => (
                    <li key={ledger.id} className="flex min-h-11 flex-wrap items-center justify-between gap-3 px-3 py-2">
                      <span className="flex items-center gap-2">
                        <Link href={`/money/${ledger.id}`} className="link">
                          {ledger.title}
                        </Link>
                        <span className="text-sm text-muted">{ledger.currency}</span>
                      </span>
                      {member && (
                        <button className="button-quiet" aria-label={`Bring back ${ledger.title}`} disabled={busy} onClick={() => bringBack(ledger)}>
                          Bring back
                        </button>
                      )}
                    </li>
                  ))}
                </ul>
              )}
            </>
          )}
        </>
      )}
      {member && (
        <SidePanel title="New ledger" open={adding} onClose={() => setAdding(false)}>
          <NewLedger team={team} />
        </SidePanel>
      )}
    </section>
  );
}
