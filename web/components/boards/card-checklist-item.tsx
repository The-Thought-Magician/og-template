"use client";

import { useState, type FormEvent } from "react";
import { Ask } from "@/components/ask";
import { api, type Checklist } from "@/lib/api";
import { type Report, type Run, useUnsaved } from "./card-parts";
import { Talk } from "@/components/talk";

/** One item of a checklist: its checkbox and text, and an Edit button that opens its text, moves and delete. */
export function ItemRow({
  item,
  above,
  below,
  first,
  last,
  member,
  busy,
  run,
  report,
  onGone,
}: {
  item: Checklist["items"][number];
  /** The item in front of this one, and the one behind the next: where this item goes when it moves up or down. */
  above: string | null;
  below: string | null;
  first: boolean;
  last: boolean;
  member: boolean;
  busy: boolean;
  run: Run;
  report: Report;
  onGone: () => void;
}) {
  // What is typed while the item is edited; null when it is shown as saved.
  const [draft, setDraft] = useState<string | null>(null);
  useUnsaved(report, `item-${item.id}`, draft !== null && draft !== item.text ? "the checklist item" : "");

  async function tick(done: boolean) {
    await run(() => api("POST", `/api/items/${item.id}`, { done }), done ? "Ticked the item." : "Unticked the item.");
  }

  async function move(before: string | null) {
    await run(() => api("POST", `/api/items/${item.id}`, { before }), "Moved the item.");
  }

  async function rename(event: FormEvent) {
    event.preventDefault();
    const sent = draft!;
    if (await run(() => api("POST", `/api/items/${item.id}`, { text: sent }), "Saved the item.")) setDraft(null);
  }

  async function remove() {
    if (await run(() => api("DELETE", `/api/items/${item.id}`), "Deleted the item.")) onGone();
  }

  if (!member)
    return (
      <li className="flex flex-wrap items-center gap-3">
        <span>{item.text}</span>
        <span className="text-sm text-muted">{item.done ? "Done" : "Not done"}</span>
      </li>
    );

  if (draft === null)
    return (
      <li className="flex items-center gap-2">
        <label className="flex min-w-0 flex-1 items-center gap-2 break-words">
          <input type="checkbox" checked={item.done} disabled={busy} onChange={(event) => tick(event.target.checked)} />
          {item.text}
        </label>
        <button type="button" className="button-plain shrink-0" aria-label={`Edit the item ${item.text}`} disabled={busy} onClick={() => setDraft(item.text)}>
          Edit
        </button>
      </li>
    );

  return (
    <li>
      <form className="flex flex-col gap-2" onSubmit={rename}>
        <input
          aria-label={`Text of ${item.text}`}
          className="input"
          required
          maxLength={200}
          autoFocus
          disabled={busy}
          value={draft}
          onChange={(event) => setDraft(event.target.value)}
        />
        <Talk />
        <div className="flex flex-wrap items-center gap-1">
          <button className="button-quiet" aria-label={`Save the text of ${item.text}`} disabled={busy || draft === item.text}>
            Save
          </button>
          <button type="button" className="button-plain" onClick={() => setDraft(null)}>
            Cancel
          </button>
          <button type="button" className="button-plain" aria-label={`Move ${item.text} up`} disabled={busy || first} onClick={() => move(above)}>
            Up
          </button>
          <button type="button" className="button-plain" aria-label={`Move ${item.text} down`} disabled={busy || last} onClick={() => move(below)}>
            Down
          </button>
          <Ask
            plain
            label="Delete"
            name={`Delete the item ${item.text}`}
            question={`Delete the item ${item.text}? This cannot be undone.`}
            yes="Yes, delete"
            no="Keep it"
            disabled={busy}
            onYes={remove}
          />
        </div>
      </form>
    </li>
  );
}
