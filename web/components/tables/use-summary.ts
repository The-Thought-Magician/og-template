"use client";

import { useEffect, useRef, useState } from "react";
import { useSession } from "@/components/session";
import { api, type TableSummary } from "@/lib/api";

/** What the summary route counts: a filter and search, the grouping, and the measures. */
export type SummaryBody = {
  filter?: unknown;
  search?: string;
  by?: string;
  step?: string;
  split?: string;
  measures: { measure: string; column?: string }[];
};

/**
 * The counts of a table for a body. It is read again when `refresh` changes. Only the newest request is kept,
 * so an older answer never replaces a newer one.
 */
export function useSummary(tableId: string, body: SummaryBody, refresh: number) {
  const { fail } = useSession();
  const [shown, setShown] = useState<{ key: string; summary: TableSummary } | null>(null);
  const [error, setError] = useState("");
  const latest = useRef(0);
  const query = JSON.stringify(body);

  useEffect(() => {
    const ticket = ++latest.current;
    const zone = Intl.DateTimeFormat().resolvedOptions().timeZone;
    api<TableSummary>("POST", `/api/tables/${tableId}/summary`, { ...JSON.parse(query), zone }).then(
      (summary) => {
        if (ticket !== latest.current) return;
        setShown({ key: query, summary });
        setError("");
      },
      (failure: unknown) => {
        if (ticket === latest.current) setError(fail(failure));
      },
    );
  }, [tableId, query, refresh, fail]);

  const summary = shown?.key === query ? shown.summary : null;
  return { summary, error, loading: summary === null && error === "" };
}
