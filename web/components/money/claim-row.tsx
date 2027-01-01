"use client";

import { useState, type FormEvent } from "react";
import { useSession } from "@/components/session";
import { Talk } from "@/components/talk";
import { decideClaim, type Entry } from "@/lib/api";
import { dayWords, moneyWords, payerName, type Ctx } from "@/lib/money";

/** One claim: who asks, what for, and the owner's buttons for the state it is in. Refusing asks for a reason. */
export function ClaimRow({ ctx, entry, decidable, onDone }: { ctx: Ctx; entry: Entry; decidable: boolean; onDone: (message: string) => void }) {
  const { fail } = useSession();
  const [refusing, setRefusing] = useState(false);
  const [reason, setReason] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  async function decide(decision: "approve" | "refuse" | "paid", why?: string) {
    setBusy(true);
    setError("");
    try {
      await decideClaim(entry.id, { decision, reason: why });
      onDone(`${entry.what}: ${decision === "approve" ? "approved" : decision === "refuse" ? "refused" : "marked as paid"}.`);
    } catch (failure) {
      setError(fail(failure));
    } finally {
      setBusy(false);
    }
  }

  function refuse(event: FormEvent) {
    event.preventDefault();
    if (reason.trim() === "") {
      setError("Say why it is refused.");
      return;
    }
    void decide("refuse", reason.trim());
  }

  return (
    <li className="flex flex-col gap-3 py-4">
      <div className="flex flex-wrap items-baseline justify-between gap-2">
        <span>
          <span className="block">{entry.what}</span>
          <span className="block text-sm text-muted">
            {dayWords(entry.day)} · Claimed by {payerName(ctx.people, entry.claimed_by)}
          </span>
          {entry.claim_reason && <span className="block text-sm">Refused: {entry.claim_reason}</span>}
        </span>
        <span className="tabular-nums">{moneyWords(entry.amount, ctx.ledger.currency, ctx.ledger.decimals)}</span>
      </div>
      {decidable && entry.state === "waiting" && !refusing && (
        <div className="flex flex-wrap gap-3">
          <button type="button" className="button" disabled={busy} onClick={() => decide("approve")}>
            Approve {entry.what}
          </button>
          <button type="button" className="button-quiet" disabled={busy} onClick={() => setRefusing(true)}>
            Refuse {entry.what}
          </button>
        </div>
      )}
      {decidable && entry.state === "waiting" && refusing && (
        <form className="flex max-w-md flex-col gap-3" onSubmit={refuse} aria-label={`Refuse ${entry.what}`}>
          <label className="flex flex-col gap-1">
            Why is it refused?
            <textarea className="input" rows={2} required maxLength={500} disabled={busy} value={reason} onChange={(event) => setReason(event.target.value)} />
            <Talk />
          </label>
          <div className="flex flex-wrap gap-3">
            <button className="button" disabled={busy}>
              Refuse the claim
            </button>
            <button type="button" className="button-quiet" disabled={busy} onClick={() => setRefusing(false)}>
              Keep it waiting
            </button>
          </div>
        </form>
      )}
      {decidable && entry.state === "approved" && (
        <div>
          <button type="button" className="button" disabled={busy} onClick={() => decide("paid")}>
            Mark {entry.what} as paid
          </button>
        </div>
      )}
      {error && <p role="alert">{error}</p>}
    </li>
  );
}
