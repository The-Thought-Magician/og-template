"use client";

import { useSearchParams } from "next/navigation";
import { Suspense, useCallback, useEffect, useState } from "react";
import type { Act } from "@/components/assistant/act";
import { Approvals } from "@/components/assistant/approvals";
import { Google } from "@/components/assistant/google";
import { AssistantChat } from "@/components/assistant/chat";
import { Browser } from "@/components/assistant/browser";
import { History } from "@/components/assistant/history";
import { Notes } from "@/components/assistant/notes";
import { Schedule } from "@/components/assistant/schedule";
import { Telegram } from "@/components/assistant/telegram";
import { useLive } from "@/components/live";
import { Page } from "@/components/page";
import { useAssistantUser, useSession } from "@/components/session";
import { Tabs } from "@/components/tabs";
import { api, request, type Overview } from "@/lib/api";

const DECIDED: Record<string, string> = {
  done: "Done.",
  refused: "Refused. Nothing was done.",
  failed: "It did not work. See Activity for why.",
  unknown: "It is not known whether this happened. Check before trying again.",
};

// The sections, in the order of the tabs. The address says which one is on show with `?show=`.
const SECTIONS = [
  { key: "chat", title: "Chat" },
  { key: "schedule", title: "Schedule" },
  { key: "memory", title: "Memory" },
  { key: "google", title: "Google" },
  { key: "browser", title: "Browser" },
  { key: "activity", title: "Activity" },
  { key: "telegram", title: "Telegram" },
] as const;
type Key = (typeof SECTIONS)[number]["key"];

export default function Assistant() {
  return (
    useAssistantUser() && (
      <Suspense>
        <Desk />
      </Suspense>
    )
  );
}

function Desk() {
  const { fail } = useSession();
  const params = useSearchParams();
  const [data, setData] = useState<Overview | null>(null);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [outcome, setOutcome] = useState("");

  // A return from Google opens the Google section, where its answer is shown.
  const asked = params.get("show");
  const show: Key = SECTIONS.find((section) => section.key === asked)?.key ?? (params.get("google") !== null ? "google" : "chat");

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

  const tabs = SECTIONS.map((section) => ({ key: section.key, title: section.title, href: `/assistant?show=${section.key}` }));
  const spending = data && (
    <p>
      AI spending today: ${data.budget.spent_usd} of ${data.budget.limit_usd}
      <span className="block text-xs text-muted">The day is counted in {data.budget.timezone}.</span>
    </p>
  );

  return (
    <Page
      title="Assistant"
      wide
      fill
      tabs={<Tabs label="Assistant sections" items={tabs} current={show} />}
      actions={
        data && (
          <button className={data.stopped ? "button" : "button-quiet"} disabled={busy} onClick={() => act("stop", { stopped: !data.stopped })}>
            {data.stopped ? "Turn on again" : "Stop everything"}
          </button>
        )
      }
    >
      {/* On a computer the section fills the rest of the screen, so the chat can keep its box at the bottom. */}
      <div className="flex min-h-0 flex-1 flex-col gap-6 wrap-break-word lg:overflow-y-auto">
        {error && <p role="alert">{error}</p>}
        {!data && !error && <p role="status">Loading</p>}
        {data && (
          <>
            {/* On the chat tab this line sits in the chat's head row, beside New chat. */}
            {show !== "chat" && spending}
            {data.stopped && (
              <p role="status" className="font-medium">
                Stopped. No tool, reminder or scheduled prompt runs until you turn it on.
              </p>
            )}
            {outcome && (
              <p role="status" className="font-medium">
                {outcome}
              </p>
            )}
            {data.approvals.length > 0 && <Approvals approvals={data.approvals} busy={busy} act={act} />}
            {show === "chat" && (
              <AssistantChat messages={data.messages} stopped={data.stopped} voiceSeconds={data.voice_seconds} reload={load} spending={spending} />
            )}
            {show === "schedule" && <Schedule reminders={data.reminders} events={data.events} busy={busy} act={act} />}
            {show === "google" && (
              // The Google part reads the address, which needs a boundary.
              <Suspense fallback={null}>
                <Google />
              </Suspense>
            )}
            {show === "browser" && <Browser />}
            {show === "memory" && <Notes notes={data.notes} busy={busy} act={act} />}
            {show === "activity" && <History notices={data.notices} activity={data.activity} busy={busy} act={act} />}
            {show === "telegram" && <Telegram telegram={data.telegram} busy={busy} act={act} />}
          </>
        )}
      </div>
    </Page>
  );
}
