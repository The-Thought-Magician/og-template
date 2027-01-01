"use client";

import { useEffect, useState } from "react";
import { aiLimits, type AiStatus } from "@/lib/api";
import { useSession } from "../session";
import { LimitForm } from "./ai-limit-form";

/** The owner's own daily AI limits on the account page. Dollars are for the assistant only. */
export function AiLimit({ assistant }: { assistant: boolean }) {
  const { fail } = useSession();
  const [start, setStart] = useState<AiStatus | null>(null);
  const [error, setError] = useState("");

  useEffect(() => {
    aiLimits().then(setStart, (error) => setError(fail(error)));
  }, [fail]);

  return (
    <section aria-labelledby="ai-limit">
      <h2 id="ai-limit" className="text-lg font-medium">
        My daily AI limit
      </h2>
      {error && (
        <p role="alert" className="mt-3">
          {error}
        </p>
      )}
      {!start && !error && (
        <p role="status" className="mt-3">
          Loading
        </p>
      )}
      {start && <LimitForm start={start} assistant={assistant} />}
    </section>
  );
}
