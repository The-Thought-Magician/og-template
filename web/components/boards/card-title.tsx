"use client";

import { useState, type FormEvent } from "react";
import { api, type Board, type Card } from "@/lib/api";
import { canChange, type Report, type Run, useUnsaved } from "./card-parts";
import { Talk } from "@/components/talk";

/** The title, as the heading of the dialog, with an Edit button beside it for a member. */
export function Title({ id, board, card, run, busy, report }: { id: string; board: Board; card: Card; run: Run; busy: boolean; report: Report }) {
  // What is typed while the title is edited; null when the saved title is shown.
  const [draft, setDraft] = useState<string | null>(null);
  useUnsaved(report, "title", draft !== null && draft !== card.title ? "the title" : "");

  async function save(event: FormEvent) {
    event.preventDefault();
    const sent = draft!;
    if (await run(() => api("POST", `/api/cards/${card.id}`, { title: sent }), "Saved the title.")) setDraft(null);
  }

  return (
    <div className="flex min-w-0 flex-1 flex-col gap-3">
      {/* The Edit button stays beside the title on a phone too, so a long title wraps before the button. */}
      <div className="flex items-center gap-2">
        <h2 id={id} className="min-w-0 flex-1 text-base font-medium break-words">
          {card.title}
        </h2>
        {canChange(board) && draft === null && (
          <button type="button" className="button-plain shrink-0" aria-label="Edit the title" disabled={busy} onClick={() => setDraft(card.title)}>
            Edit
          </button>
        )}
      </div>
      {draft !== null && (
        <form aria-label="Change the title" className="flex flex-col gap-2" onSubmit={save}>
          <label className="flex flex-col gap-1">
            Title
            <input
              className="input"
              required
              maxLength={200}
              autoFocus
              disabled={busy}
              value={draft}
              onChange={(event) => setDraft(event.target.value)}
            />
            <Talk />
          </label>
          <div className="flex flex-wrap gap-3">
            <button className="button" disabled={busy || draft === card.title}>
              Save the title
            </button>
            <button type="button" className="button-quiet" onClick={() => setDraft(null)}>
              Cancel
            </button>
          </div>
        </form>
      )}
    </div>
  );
}
