"use client";

import { Suspense, useCallback, useEffect, useState } from "react";
import type { Act } from "@/components/assistant/act";
import { Approvals } from "@/components/assistant/approvals";
import { Google } from "@/components/assistant/google";
import { AssistantChat } from "@/components/assistant/chat";
import { History } from "@/components/assistant/history";
import { Notes } from "@/components/assistant/notes";
import { Schedule } from "@/components/assistant/schedule";
import { Telegram } from "@/components/assistant/telegram";
import { useLive } from "@/components/live";
import { Page } from "@/components/page";
import { useAssistantUser, useSession } from "@/components/session";
import { api, request, type Overview } from "@/lib/api";

const DECIDED: Record<string, string> = {
  done: "Done.",
  refused: "Refused. Nothing was done.",
  failed: "It did not work. See Activity for why.",
  unknown: "It is not known whether this happened. Check before trying again.",
};

export default function Assistant() {
  return useAssistantUser() && <Desk />;
}

function Desk() {
  const { fail } = useSession();
  const [data, setData] = useState<Overview | null>(null);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [outcome, setOutcome] = useState("");

  const load = useCallback(
    () =>
      api<Overview>("GET", "/api/assistant").then(setData, (error) => {
        setError(fail(error));
      }),
    [fail],
  );

  // Telegram and the scheduler change things too, so coming back to the page loads again.
  useEffect(() => {
    load();
    window.addEventListener("focus", load);
    return () => window.removeEventListener("focus", load);
  }, [load]);
  useLive("assistant", load);

  const act: Act = async (path, body) => {
    setBusy(true);
    setError("");
    setOutcome("");
    let worked = true;
    try {
      const response = await request("POST", `/api/assistant/${path}`, body);
      if (path.startsWith("approvals/")) setOutcome(DECIDED[(await response.json()).status]);
    } catch (error) {
      setError(fail(error));
      worked = false;
    }
    await load();
    setBusy(false);
    return worked;
  };

  return (
    <Page title="Assistant">
      {error && (
        <p role="alert" className="mt-4">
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
          <div className="mt-6 flex flex-wrap items-center justify-between gap-3">
            <p className="tabular-nums">
              AI spending today: ${data.budget.spent_usd.toFixed(4)} of ${data.budget.limit_usd.toFixed(2)}
              <span className="block text-sm text-muted">The day is counted in {data.budget.timezone}.</span>
            </p>
            <button className={data.stopped ? "button" : "button-quiet"} disabled={busy} onClick={() => act("stop", { stopped: !data.stopped })}>
              {data.stopped ? "Turn on again" : "Stop everything"}
            </button>
          </div>
          {data.stopped && (
            <p role="status" className="mt-3 font-medium">
              Stopped. No tool, reminder or scheduled prompt runs until you turn it on.
            </p>
          )}
          <Approvals approvals={data.approvals} busy={busy} act={act} />
          {outcome && (
            <p role="status" className="mt-3 font-medium">
              {outcome}
            </p>
          )}
          <AssistantChat messages={data.messages} stopped={data.stopped} voiceSeconds={data.voice_seconds} reload={load} />
          <Schedule reminders={data.reminders} events={data.events} busy={busy} act={act} />
          {/* The Google part reads the address, which needs a boundary. */}
          <Suspense fallback={null}>
            <Google />
          </Suspense>
          <Notes notes={data.notes} busy={busy} act={act} />
          <History notices={data.notices} activity={data.activity} busy={busy} act={act} />
          <Telegram telegram={data.telegram} busy={busy} act={act} />
        </>
      )}
    </Page>
  );
}
