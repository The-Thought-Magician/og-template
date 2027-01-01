"use client";

import Link from "next/link";
import { useEffect, useState } from "react";
import { Empty } from "@/components/empty";
import { Icon } from "@/components/icon";
import { Page } from "@/components/page";
import { useInsightsUser, useSession } from "@/components/session";
import { SidePanel } from "@/components/side-panel";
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
  // The New insight panel is open while this is true. A new insight is made there, not on the page.
  const [making, setMaking] = useState(false);

  useEffect(() => {
    Promise.all([api<Source[]>("GET", "/api/insights/sources"), api<InsightSummary[]>("GET", "/api/insights")]).then(
      ([sources, past]) => setData({ sources, past }),
      (error) => setError(fail(error)),
    );
  }, [fail]);

  const source = data?.sources.find((source) => source.id === picked) ?? data?.sources[0];

  return (
    <Page
      title="Insights"
      wide
      actions={
        data && (
          <button type="button" className="button" onClick={() => setMaking(true)}>
            <Icon name="plus" />
            New insight
          </button>
        )
      }
    >
      {error && (
        <p role="alert" className="mt-4">
          {error}
        </p>
      )}
      {!data && !error && (
        <p role="status" className="mt-4">
          Loading
        </p>
      )}
      {data && (
        <section className="mt-2 wrap-break-word">
          <h2 className="text-base">Past insights</h2>
          {data.past.length === 0 ? (
            <div className="mt-3">
              <Empty icon="sparkles" title="No insights yet. Your reports will be listed here." />
            </div>
          ) : (
            <ul className="list mt-3">
              {data.past.map((insight) => (
                <li key={insight.id}>
                  <Link href={`/insights/${insight.id}`} className="list-row justify-between">
                    <span className="min-w-0 truncate">{insight.title}</span>
                    <span className="shrink-0 text-xs text-muted">
                      <Time at={insight.created_at} />
                    </span>
                  </Link>
                </li>
              ))}
            </ul>
          )}
        </section>
      )}
      <SidePanel title="New insight" open={making} onClose={() => setMaking(false)}>
        {data && data.sources.length > 1 && (
          <label className="field mb-4">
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
      </SidePanel>
    </Page>
  );
}
