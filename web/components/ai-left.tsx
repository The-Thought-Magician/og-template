"use client";

import { useEffect, useState } from "react";
import { api, type AiLeft as Left } from "@/lib/api";

/** What is left of today's AI requests: for a team, or for the person when no team is given. */
export function AiLeft({ team }: { team?: string }) {
  const [left, setLeft] = useState<Left | null>(null);
  const [failed, setFailed] = useState(false);

  useEffect(() => {
    const query = team ? `?team=${encodeURIComponent(team)}` : "";
    api<Left>("GET", `/api/ai/usage${query}`).then(setLeft, () => setFailed(true));
  }, [team]);

  if (failed) return <p role="alert" className="mt-4 text-sm">Could not read the AI requests left today.</p>;
  if (!left) return null;
  return (
    <p className="mt-4 text-sm text-muted">
      AI requests left today: {left.left} of {left.limit}.
    </p>
  );
}
