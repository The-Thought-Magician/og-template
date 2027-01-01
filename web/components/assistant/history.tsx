import type { Activity, Notice } from "@/lib/api";
import { Time } from "../time";
import type { Act } from "./act";

const DELIVERY = { waiting: "Not sent to Telegram", sent: "Sent to Telegram", unconfirmed: "May not have arrived on Telegram" };

export function History({ notices, activity, busy, act }: { notices: Notice[]; activity: Activity[]; busy: boolean; act: Act }) {
  return (
    <>
      <section aria-labelledby="notices" className="flex flex-col gap-3">
        <h2 id="notices" className="text-base">Recent messages to you</h2>
        {notices.length === 0 && <p className="text-muted">None yet.</p>}
        <ul className="list">
          {notices.map((notice) => (
            <li key={notice.id} className="p-3">
              <p className="whitespace-pre-wrap">{notice.text}</p>
              <p className="text-xs text-muted">
                <Time at={notice.created_at} />. {DELIVERY[notice.delivery]}
              </p>
            </li>
          ))}
        </ul>
      </section>
      <section aria-labelledby="activity" className="flex flex-col gap-3">
        <h2 id="activity" className="text-base">Activity</h2>
        {activity.length === 0 && <p className="text-muted">The assistant has not used a tool yet.</p>}
        <ul className="list">
          {activity.map((entry) => (
            <li key={entry.id} className="flex flex-col gap-1 p-3">
              <p>
                <span className="font-medium">{entry.tool.replaceAll("_", " ")}</span>: {entry.status}
              </p>
              <p className="text-xs text-muted">
                <Time at={entry.created_at} />
              </p>
              {(entry.preview || entry.result) && (
                <details>
                  <summary className="link cursor-pointer">Details</summary>
                  <p className="whitespace-pre-wrap text-sm">{entry.preview}</p>
                  <p className="mt-2 whitespace-pre-wrap text-sm text-muted">{entry.result}</p>
                </details>
              )}
              {entry.can_undo && (
                <button className="button-quiet" disabled={busy} onClick={() => act(`actions/${entry.id}/undo`)}>
                  Undo<span className="sr-only">: {entry.preview}</span>
                </button>
              )}
            </li>
          ))}
        </ul>
      </section>
    </>
  );
}
