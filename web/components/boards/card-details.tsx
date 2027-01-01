"use client";

import { useState, type FormEvent } from "react";
import { Time } from "@/components/time";
import { api, type Board, type Card } from "@/lib/api";
import { DUE_WORDS, dueState } from "@/lib/boards";
import { canChange, Part, type Report, type Run, useUnsaved } from "./card-parts";
import { Talk } from "@/components/talk";

/** The value of a datetime-local field for an instant, in the person's own time zone. */
export function localInput(iso: string): string {
  const at = new Date(iso);
  const pad = (part: number) => String(part).padStart(2, "0");
  return `${at.getFullYear()}-${pad(at.getMonth() + 1)}-${pad(at.getDate())}T${pad(at.getHours())}:${pad(at.getMinutes())}`;
}

/** The instant of a datetime-local value in the person's own time zone, as ISO with its zone. */
export const isoOf = (local: string) => new Date(local).toISOString();

/**
 * The description or the due date, one of them: the card's main column has the first and its side column the second.
 * Each is edited behind its own Edit button.
 */
export function Details({ board, card, run, busy, report, only }: { board: Board; card: Card; run: Run; busy: boolean; report: Report; only: "description" | "due" }) {
  const member = canChange(board);
  // What is typed while each is edited; null when the saved value is shown.
  const [text, setText] = useState<string | null>(null);
  // The saved description when its editing began, to see whether someone changed it meanwhile.
  const [from, setFrom] = useState("");
  const [due, setDue] = useState<string | null>(null);
  const zone = Intl.DateTimeFormat().resolvedOptions().timeZone;
  useUnsaved(report, "description", only === "due" || text === null || text === card.description ? "" : "the description");
  useUnsaved(report, "due-date", only === "description" || due === null || due === (card.due_at ? localInput(card.due_at) : "") ? "" : "the due date");

  async function saveDescription(event: FormEvent) {
    event.preventDefault();
    const sent = text!;
    if (await run(() => api("POST", `/api/cards/${card.id}`, { description: sent }), "Saved the description.")) setText(null);
  }

  async function saveDue(event: FormEvent) {
    event.preventDefault();
    const sent = due!;
    if (await run(() => api("POST", `/api/cards/${card.id}`, { due_at: isoOf(sent) }), "Saved the due date.")) setDue(null);
  }

  async function clearDue() {
    if (await run(() => api("POST", `/api/cards/${card.id}`, { due_at: null }), "Cleared the due date.")) setDue(null);
  }

  async function markDone(done: boolean) {
    await run(() => api("POST", `/api/cards/${card.id}`, { due_done: done }), done ? "Marked the date done." : "Marked the date not done.");
  }

  return (
    <>
      {only === "description" && (
        <Part
          title="Description"
          action={
            member &&
            text === null && (
              <button
                type="button"
                className="button-plain"
                aria-label="Edit the description"
                disabled={busy}
                onClick={() => {
                  setFrom(card.description);
                  setText(card.description);
                }}
              >
                Edit
              </button>
            )
          }
        >
          {text === null ? (
            <p className="whitespace-pre-wrap">{card.description || "No description yet."}</p>
          ) : (
            <form aria-label="Description" className="flex flex-col gap-3" onSubmit={saveDescription}>
              {card.description !== from && card.description !== text && (
                <div role="alert" className="flex flex-col gap-2 rounded-md border border-border p-3">
                  <p>Someone changed the description while you were typing. Saving replaces their text.</p>
                  <p className="whitespace-pre-wrap">{card.description}</p>
                </div>
              )}
              <label className="flex flex-col gap-1">
                Description
                <textarea
                  className="input min-h-32 py-2"
                  maxLength={20000}
                  autoFocus
                  disabled={busy}
                  value={text}
                  onChange={(event) => setText(event.target.value)}
                />
                <Talk />
              </label>
              <div className="flex flex-wrap gap-3">
                <button className="button" disabled={busy}>
                  Save the description
                </button>
                <button type="button" className="button-plain" onClick={() => setText(null)}>
                  Cancel
                </button>
              </div>
            </form>
          )}
        </Part>
      )}
      {only === "due" && (
        <Part title="Due date">
          <div className="flex items-center justify-between gap-2">
            <p className="min-w-0">{card.due_at ? <><Time at={card.due_at} />, {DUE_WORDS[dueState(card, new Date())]}</> : "No due date."}</p>
            {member && due === null && (
              <button
                type="button"
                className="button-plain shrink-0"
                aria-label="Edit the due date"
                disabled={busy}
                onClick={() => setDue(card.due_at ? localInput(card.due_at) : "")}
              >
                Edit
              </button>
            )}
          </div>
          {member && card.due_at && (
            <label className="flex items-center gap-2 self-start">
              <input type="checkbox" checked={card.due_done} disabled={busy} onChange={(event) => markDone(event.target.checked)} />
              Done
            </label>
          )}
          {member && due !== null && (
            <form aria-label="Due date" className="flex flex-col gap-3" onSubmit={saveDue}>
              <label className="flex flex-col gap-1">
                Due date and time
                <input type="datetime-local" className="input" autoFocus disabled={busy} value={due} onChange={(event) => setDue(event.target.value)} />
              </label>
              <p className="text-sm text-muted">Times are in {zone}.</p>
              <div className="flex flex-wrap items-center gap-3">
                <button className="button-quiet" disabled={busy || due === ""}>
                  Save the date
                </button>
                {card.due_at && (
                  <button type="button" className="button-plain" disabled={busy} onClick={clearDue}>
                    Clear the date
                  </button>
                )}
                <button type="button" className="button-plain" onClick={() => setDue(null)}>
                  Cancel
                </button>
              </div>
            </form>
          )}
        </Part>
      )}
    </>
  );
}
