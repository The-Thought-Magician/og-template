"use client";

import Link from "next/link";
import { useEffect, useState } from "react";
import { Page } from "@/components/page";
import { useInsightsUser, useSession } from "@/components/session";
import { SourceForm } from "@/components/source-form";
import { Time } from "@/components/time";
import { api, type InsightSummary, type Source } from "@/lib/api";

export default function Insights() {
  return useInsightsUser() && <Overview />;
}

function Overview() {
  const { fail } = useSession();
  const [data, setData] = useState<{ sources: Source[]; past: InsightSummary[] } | null>(null);
  const [error, setError] = useState("");
  const [picked, setPicked] = useState("");

  useEffect(() => {
    Promise.all([api<Source[]>("GET", "/api/insights/sources"), api<InsightSummary[]>("GET", "/api/insights")]).then(
      ([sources, past]) => setData({ sources, past }),
      (error) => setError(fail(error)),
    );
  }, [fail]);

  const source = data?.sources.find((source) => source.id === picked) ?? data?.sources[0];

  return (
    <Page title="Insights">
      {error && (
        <p role="alert" className="mt-6">
          {error}
        </p>
      )}
      {!data && !error && (
        <p role="status" className="mt-6">
          Loading
        </p>
      )}
      {data && (
        <>
          <section className="panel mt-6 flex flex-col gap-4">
            {data.sources.length > 1 && (
              <label className="flex flex-col gap-1">
                Source
                <select className="input" value={picked} onChange={(e) => setPicked(e.target.value)}>
                  {data.sources.map((source) => (
                    <option key={source.id} value={source.id}>
                      {source.name}
                    </option>
                  ))}
                </select>
              </label>
            )}
            {source ? <SourceForm key={source.id} source={source} /> : <p>No sources are available.</p>}
          </section>
          <section className="mt-10">
            <h2>Past insights</h2>
            {data.past.length === 0 && <p className="mt-2">No insights yet. Your reports will be listed here.</p>}
            <ul className="mt-2 divide-y divide-border">
              {data.past.map((insight) => (
                <li key={insight.id} className="flex flex-col gap-1 py-4 sm:flex-row sm:items-baseline sm:justify-between sm:gap-4">
                  <Link href={`/insights/${insight.id}`} className="link">
                    {insight.title}
                  </Link>
                  <p className="text-sm text-muted">
                    <Time at={insight.created_at} />
                  </p>
                </li>
              ))}
            </ul>
          </section>
        </>
      )}
    </Page>
  );
}
