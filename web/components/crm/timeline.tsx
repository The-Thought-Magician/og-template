"use client";

import { useEffect, useRef, useState } from "react";
import { useSession } from "@/components/session";
import { type ApiError, type Crm, type CrmEntry, crmApi } from "@/lib/api";
import { TimelineItem } from "./timeline-item";
import type { Act } from "./use-act";

/**
 * The timeline of a record, newest first. It is read again when `version` changes. `action` is a button for the head
 * row, such as Log an email.
 */
export function Timeline({ crm, row, version, busy, act, action }: { crm: Crm; row: string; version: number; busy: boolean; act: Act; action?: React.ReactNode }) {
  const { fail } = useSession();
  const [entries, setEntries] = useState<CrmEntry[] | null>(null);
  const [error, setError] = useState("");
  const heading = useRef<HTMLHeadingElement>(null);

  useEffect(() => {
    crmApi.timeline(crm.id, row).then(
      (answer) => {
        setEntries(answer);
        setError("");
      },
      (failure: ApiError) => setError(fail(failure)),
    );
  }, [crm.id, row, version, fail]);

  return (
    <section aria-labelledby="timeline-title" className="flex flex-col gap-3">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <h2 id="timeline-title" ref={heading} tabIndex={-1} className="text-base">
          Timeline
        </h2>
        {action}
      </div>
      {error && <p role="alert">{error}</p>}
      {!entries && !error && <p role="status">Loading</p>}
      {entries && entries.length === 0 && <p>Nothing is written on this yet.</p>}
      {entries && entries.length > 0 && (
        <ol className="list">
          {entries.map((entry) => (
            <TimelineItem key={entry.id} crm={crm} row={row} entry={entry} busy={busy} act={act} onGone={() => heading.current?.focus()} />
          ))}
        </ol>
      )}
    </section>
  );
}
