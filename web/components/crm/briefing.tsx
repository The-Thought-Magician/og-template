"use client";

import Link from "next/link";
import { useState } from "react";
import { useSession } from "@/components/session";
import { type ApiError, type Crm, crmApi } from "@/lib/api";

/** What the AI says before a call, from a record's timeline and its links. When the team's owner has not let it read rows, it says where to turn that on. */
export function Briefing({ crm, row }: { crm: Crm; row: string }) {
  const { fail } = useSession();
  const [busy, setBusy] = useState(false);
  const [summary, setSummary] = useState("");
  const [problem, setProblem] = useState("");
  const [notAllowed, setNotAllowed] = useState(false);

  async function ask() {
    setBusy(true);
    setSummary("");
    setProblem("");
    setNotAllowed(false);
    try {
      setSummary((await crmApi.briefing(crm.id, row)).summary);
    } catch (failure) {
      setProblem(fail(failure));
      setNotAllowed((failure as ApiError).status === 403);
    } finally {
      setBusy(false);
    }
  }

  return (
    <section aria-labelledby="briefing-title" className="panel flex max-w-2xl flex-col gap-3">
      <h2 id="briefing-title" className="text-base">
        Before the call
      </h2>
      <button type="button" className="button self-start" disabled={busy} onClick={() => void ask()}>
        What should I know before the call?
      </button>
      {busy && <p role="status">Reading what is written here.</p>}
      {summary && <p className="whitespace-pre-line">{summary}</p>}
      {problem && <p role="alert">{problem}</p>}
      {notAllowed && (
        <p className="text-sm">
          Ask the team&apos;s owner to let the AI read rows. The owner turns it on in{" "}
          <Link href={`/teams/${crm.team_id}`} className="link">
            the team&apos;s page
          </Link>
          , under Let the AI read rows to answer questions.
        </p>
      )}
    </section>
  );
}
