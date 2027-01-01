"use client";

import { useEffect, useRef, useState } from "react";
import { useSession } from "@/components/session";
import { type ApiError, type Crm, type CrmEntry, crmApi } from "@/lib/api";
import { TimelineItem } from "./timeline-item";
import type { Act } from "./use-act";

/** The timeline of a record, newest first. It is read again when `version` changes. */
export function Timeline({ crm, row, version, busy, act }: { crm: Crm; row: string; version: number; busy: boolean; act: Act }) {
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
    <section aria-labelledby="timeline-title" className="flex max-w-2xl flex-col gap-3">
      <h2 id="timeline-title" ref={heading} tabIndex={-1} className="text-base">
        Timeline
      </h2>
      {error && <p role="alert">{error}</p>}
      {!entries && !error && <p role="status">Loading</p>}
      {entries && entries.length === 0 && <p>Nothing is written on this yet.</p>}
      {entries && entries.length > 0 && (
        <ol className="flex flex-col gap-3">
          {entries.map((entry) => (
            <TimelineItem key={entry.id} crm={crm} row={row} entry={entry} busy={busy} act={act} onGone={() => heading.current?.focus()} />
          ))}
        </ol>
      )}
    </section>
  );
}
