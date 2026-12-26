"use client";

import { useState, type Dispatch, type FormEvent, type SetStateAction } from "react";
import { Time } from "@/components/time";
import { api, type Board, type Card } from "@/lib/api";
import { dueState } from "@/lib/boards";
import { canChange, Part, type Run } from "./card-parts";

/** A description being edited, and the card it belongs to. */
export type Draft = { card: string; text: string };

const WORDS: Record<ReturnType<typeof dueState>, string> = {
  none: "No due date",
  done: "Done",
  late: "Late",
  soon: "Due within a day",
  later: "Due later",
};

/** The value of a datetime-local field for an instant, in the person's own time zone. */
export function localInput(iso: string): string {
  const at = new Date(iso);
  const pad = (part: number) => String(part).padStart(2, "0");
  return `${at.getFullYear()}-${pad(at.getMonth() + 1)}-${pad(at.getDate())}T${pad(at.getHours())}:${pad(at.getMinutes())}`;
}

/** The instant of a datetime-local value in the person's own time zone, as ISO with its zone. */
export const isoOf = (local: string) => new Date(local).toISOString();

export function Details({
  board,
  card,
  run,
  busy,
  draft,
  setDraft,
}: {
  board: Board;
  card: Card;
  run: Run;
  busy: boolean;
  draft: Draft | null;
  setDraft: Dispatch<SetStateAction<Draft | null>>;
}) {
  const member = canChange(board);
  // What is typed is kept while the card is read again; null means the saved value is shown.
  const [title, setTitle] = useState<string | null>(null);
  const [due, setDue] = useState<string | null>(null);
  const text = draft?.card === card.id ? draft.text : null;
  const value = due ?? (card.due_at ? localInput(card.due_at) : "");
  const zone = Intl.DateTimeFormat().resolvedOptions().timeZone;

  async function saveTitle(event: FormEvent) {
    event.preventDefault();
    const sent = title!;
    if (await run(() => api("POST", `/api/cards/${card.id}`, { title: sent }), "Saved the title.")) {
      setTitle(null);
    }
  }

  async function saveDescription(event: FormEvent, sent: string) {
    event.preventDefault();
    if (await run(() => api("POST", `/api/cards/${card.id}`, { description: sent }), "Saved the description.")) {
      setDraft(null);
    }
  }

  async function saveDue(event: FormEvent) {
    event.preventDefault();
    const sent = value;
    if (await run(() => api("POST", `/api/cards/${card.id}`, { due_at: isoOf(sent) }), "Saved the due date.")) {
      setDue(null);
    }
  }

  async function clearDue() {
    if (await run(() => api("POST", `/api/cards/${card.id}`, { due_at: null }), "Cleared the due date.")) setDue(null);
  }

  async function markDone(done: boolean) {
    await run(() => api("POST", `/api/cards/${card.id}`, { due_done: done }), done ? "Marked the date done." : "Marked the date not done.");
  }

  return (
    <>
      {member && (
        <form aria-label="Title" className="flex flex-col gap-2" onSubmit={saveTitle}>
          <label className="flex flex-col gap-1">
            Title
            <input className="input" required maxLength={200} disabled={busy} value={title ?? card.title} onChange={(event) => setTitle(event.target.value)} />
          </label>
          <button className="button-quiet self-start" disabled={busy || title === null}>
            Save the title
          </button>
        </form>
      )}
      <Part title="Description">
        {text === null ? (
          <>
            <p className="whitespace-pre-wrap">{card.description || "No description yet."}</p>
            {member && (
              <button
                type="button"
                className="button-quiet self-start"
                disabled={busy}
                onClick={() => setDraft({ card: card.id, text: card.description })}
              >
                Edit the description
              </button>
            )}
          </>
        ) : (
          <form aria-label="Description" className="flex flex-col gap-3" onSubmit={(event) => saveDescription(event, text)}>
            <label className="flex flex-col gap-1">
              Description
              <textarea
                className="input min-h-32 py-2"
                maxLength={20000}
                disabled={busy}
                value={text}
                onChange={(event) => setDraft({ card: card.id, text: event.target.value })}
              />
            </label>
            <div className="flex flex-wrap gap-3">
              <button className="button" disabled={busy}>
                Save the description
              </button>
              <button type="button" className="button-quiet" onClick={() => setDraft(null)}>
                Cancel
              </button>
            </div>
          </form>
        )}
      </Part>
      <Part title="Due date">
        <p>{card.due_at ? <><Time at={card.due_at} />, {WORDS[dueState(card, new Date())]}</> : "No due date."}</p>
        {member && (
          <form aria-label="Due date" className="flex flex-col gap-3" onSubmit={saveDue}>
            <label className="flex flex-col gap-1">
              Due date and time
              <input type="datetime-local" className="input" disabled={busy} value={value} onChange={(event) => setDue(event.target.value)} />
            </label>
            <p className="text-sm text-muted">Times are in {zone}.</p>
            <div className="flex flex-wrap items-center gap-3">
              <button className="button-quiet" disabled={busy || value === ""}>
                Save the date
              </button>
              {card.due_at && (
                <>
                  <button type="button" className="button-quiet" disabled={busy} onClick={clearDue}>
                    Clear the date
                  </button>
                  <label className="flex items-center gap-2">
                    <input type="checkbox" checked={card.due_done} disabled={busy} onChange={(event) => markDone(event.target.checked)} />
                    Done
                  </label>
                </>
              )}
            </div>
          </form>
        )}
      </Part>
    </>
  );
}
