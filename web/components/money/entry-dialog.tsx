"use client";

import { useEffect, useId, useRef, useState } from "react";
import { Ask } from "@/components/ask";
import { useSession } from "@/components/session";
import { askPayBack, deleteEntry, receiptLink, type Entry } from "@/lib/api";
import { dayWords, moneyWords, payerName, safeLink, type Ctx } from "@/lib/money";
import { EntryEdit } from "./entry-edit";

const STATE_WORDS: Record<Entry["state"], string> = { ok: "Not claimed", waiting: "Waiting for approval", approved: "Approved, not paid yet", refused: "Refused", paid: "Paid back" };

/** One entry in a dialog: what it says, the receipt, "Pay me back", the change and the delete. Focus goes back when it closes. */
export function EntryDialog({ ctx, entry, onClose, onChanged, onDeleted }: { ctx: Ctx; entry: Entry; onClose: () => void; onChanged: () => void; onDeleted: () => void }) {
  const { fail } = useSession();
  const shell = useRef<HTMLDialogElement>(null);
  // Set when the entry is deleted: then focus goes to the list, not back to the row that is gone.
  const gone = useRef(false);
  const titleId = useId();
  const [busy, setBusy] = useState(false);
  const [news, setNews] = useState("");
  const [error, setError] = useState("");
  const money = (units: number) => moneyWords(units, ctx.ledger.currency, ctx.ledger.decimals);
  const category = ctx.ledger.categories.find((item) => item.id === entry.category_id);
  const locked = entry.state === "approved" || entry.state === "paid";
  const canChange = ctx.writable && (ctx.owner || !locked);
  const canDelete = canChange;
  const canPayBack = ctx.writable && entry.kind === "spending" && (entry.state === "ok" || entry.state === "refused") && entry.shares.length === 0 && (entry.paid_by ?? entry.made_by) === ctx.me;

  useEffect(() => {
    const opener = document.activeElement as HTMLElement | null;
    shell.current!.showModal();
    return () => {
      if (!gone.current) opener?.focus();
    };
  }, []);

  // Runs one change of the entry. Buttons are off while it runs; a failure keeps the dialog open and says why.
  async function run(change: () => Promise<unknown>, done: string, after: () => void = onChanged) {
    setBusy(true);
    setError("");
    setNews("");
    try {
      await change();
      setNews(done);
      after();
    } catch (failure) {
      setError(fail(failure));
    } finally {
      setBusy(false);
    }
  }

  async function openReceipt() {
    setBusy(true);
    setError("");
    try {
      const safe = safeLink((await receiptLink(entry.id)).url);
      if (safe) {
        const link = document.createElement("a");
        link.href = safe;
        link.rel = "noreferrer";
        link.click();
      } else {
        setError("The receipt cannot be opened.");
      }
    } catch (failure) {
      setError(fail(failure));
    } finally {
      setBusy(false);
    }
  }

  return (
    <dialog ref={shell} aria-labelledby={titleId} className="panel m-auto max-w-xl" onClose={onClose}>
      <h2 id={titleId}>{entry.what}</h2>
      <dl className="mt-4 grid grid-cols-2 gap-2 text-sm">
        <dt className="text-muted">Category</dt>
        <dd>{category?.title ?? ""}</dd>
        <dt className="text-muted">Day</dt>
        <dd>{dayWords(entry.day)}</dd>
        <dt className="text-muted">{entry.kind === "spending" ? "Money out" : "Money in"}</dt>
        <dd className="tabular-nums">{money(entry.amount)}</dd>
        <dt className="text-muted">Who paid</dt>
        <dd>{payerName(ctx.people, entry.paid_by)}</dd>
        <dt className="text-muted">Made by</dt>
        <dd>{payerName(ctx.people, entry.made_by)}</dd>
        <dt className="text-muted">Claim</dt>
        <dd>{STATE_WORDS[entry.state]}</dd>
        {entry.shares.length > 0 && (
          <>
            <dt className="text-muted">Shares</dt>
            <dd>
              <ul>
                {entry.shares.map((share, index) => (
                  <li key={index}>
                    {share.user_id === null ? "Someone who left" : payerName(ctx.people, share.user_id)}: {money(share.amount)}
                  </li>
                ))}
              </ul>
            </dd>
          </>
        )}
        {entry.note && (
          <>
            <dt className="text-muted">Note</dt>
            <dd className="whitespace-pre-wrap">{entry.note}</dd>
          </>
        )}
        {entry.claim_reason && (
          <>
            <dt className="text-muted">Why refused</dt>
            <dd>{entry.claim_reason}</dd>
          </>
        )}
      </dl>
      {error && (
        <p role="alert" className="mt-4">
          {error}
        </p>
      )}
      {news && (
        <p role="status" className="mt-4">
          {news}
        </p>
      )}
      <div className="mt-4 flex flex-wrap gap-3">
        {entry.receipt_id && (
          <button type="button" className="button-quiet" disabled={busy} onClick={openReceipt}>
            Open the receipt
          </button>
        )}
        {canPayBack && (
          <button type="button" className="button" disabled={busy} onClick={() => run(() => askPayBack(entry.id), "Asked to be paid back.")}>
            Pay me back
          </button>
        )}
      </div>
      {canChange ? (
        <div className="mt-6">
          <EntryEdit ctx={ctx} entry={entry} busy={busy} onBusy={setBusy} onSaved={(message) => { setNews(message); onChanged(); }} />
        </div>
      ) : (
        <p className="mt-6 text-sm text-muted">{ctx.writable ? "You can see this entry. Only an owner can change it now." : "You can see this entry."}</p>
      )}
      {canDelete && (
        <div className="mt-6">
          <Ask
            label="Delete this entry"
            question="Delete this entry? This cannot be undone."
            yes="Delete it"
            no="Keep it"
            disabled={busy}
            onYes={() => run(() => deleteEntry(entry.id), "Deleted the entry.", () => {
              gone.current = true;
              onDeleted();
            })}
          />
        </div>
      )}
      <button type="button" className="button-quiet mt-6" onClick={() => shell.current!.close()}>
        Close
      </button>
    </dialog>
  );
}
