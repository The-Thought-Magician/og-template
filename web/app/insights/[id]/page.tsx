"use client";

import { notFound, useParams } from "next/navigation";
import { useEffect, useState } from "react";
import { Chat } from "@/components/chat";
import { Page } from "@/components/page";
import { Report } from "@/components/report";
import { useInsightsUser, useSession } from "@/components/session";
import { api, type ApiError, type Insight } from "@/lib/api";

export default function InsightPage() {
  const user = useInsightsUser();
  const { id } = useParams<{ id: string }>();
  return user && <Detail key={id} id={id} />;
}

function Detail({ id }: { id: string }) {
  const { fail } = useSession();
  const [insight, setInsight] = useState<Insight | null>(null);
  const [error, setError] = useState("");
  const [missing, setMissing] = useState(false);

  useEffect(() => {
    api<Insight>("GET", `/api/insights/${id}`).then(setInsight, (error: ApiError) => {
      if (error.status === 404) setMissing(true);
      else setError(fail(error));
    });
  }, [id, fail]);

  if (missing) notFound();

  return (
    <Page title={insight ? insight.title : "Insight"} wide>
      {error && (
        <p role="alert" className="mt-4">
          {error}
        </p>
      )}
      {!insight && !error && (
        <p role="status" className="mt-4">
          Loading
        </p>
      )}
      {insight && (
        <div className="wrap-break-word">
          <Report insight={insight} />
          <Chat insight={insight} />
        </div>
      )}
    </Page>
  );
}
