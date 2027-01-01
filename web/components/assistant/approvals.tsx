import type { Approval } from "@/lib/api";
import { Time } from "../time";
import type { Act } from "./act";

export function Approvals({ approvals, busy, act }: { approvals: Approval[]; busy: boolean; act: Act }) {
  return (
    <section aria-labelledby="approvals" className="mt-8">
      <h2 id="approvals">Waiting for you</h2>
      {approvals.length === 0 && <p className="mt-2 text-muted">Nothing is waiting.</p>}
      <ul className="mt-3 flex flex-col gap-4">
        {approvals.map((approval) => (
          <li key={approval.id} className="panel min-w-0">
            {/* The server builds this from the exact values that will be used. */}
            <p id={approval.id} className="wrap-break-word whitespace-pre-wrap">
              {approval.preview}
            </p>
            <p className="mt-2 text-sm text-muted">
              Expires <Time at={approval.expires_at} />
            </p>
            <div className="mt-3 flex flex-wrap gap-3">
              <button className="button" aria-describedby={approval.id} disabled={busy} onClick={() => act(`approvals/${approval.id}/approve`)}>
                Approve
              </button>
              <button className="button-quiet" aria-describedby={approval.id} disabled={busy} onClick={() => act(`approvals/${approval.id}/refuse`)}>
                Refuse
              </button>
            </div>
          </li>
        ))}
      </ul>
    </section>
  );
}
