"use client";

import { useState, type FormEvent } from "react";
import { Ask } from "@/components/ask";
import { api, type Checklist } from "@/lib/api";
import type { Run } from "./card-parts";

/** One item of a checklist: ticked, renamed, moved and deleted from here. */
export function ItemRow({
  item,
  above,
  below,
  first,
  last,
  member,
  busy,
  run,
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
  onGone: () => void;
}) {
  const [draft, setDraft] = useState<string | null>(null);
  // A new question after each yes, so that the old button does not take the focus back.
  const [asked, setAsked] = useState(0);

  async function tick(done: boolean) {
    await run(() => api("POST", `/api/items/${item.id}`, { done }), done ? "Ticked the item." : "Unticked the item.");
  }

  async function move(before: string | null) {
    await run(() => api("POST", `/api/items/${item.id}`, { before }), "Moved the item.");
  }

  async function rename(event: FormEvent) {
    event.preventDefault();
    const sent = draft!;
    if (await run(() => api("POST", `/api/items/${item.id}`, { text: sent }), "Saved the item.")) {
      setDraft(null);
    }
  }

  async function remove() {
    if (await run(() => api("DELETE", `/api/items/${item.id}`), "Deleted the item.")) {
      setAsked((count) => count + 1);
      onGone();
    }
  }

  if (!member)
    return (
      <li className="flex flex-wrap items-center gap-3">
        <span>{item.text}</span>
        <span className="text-sm text-muted">{item.done ? "Done" : "Not done"}</span>
      </li>
    );

  return (
    <li className="flex flex-col gap-2">
      <label className="flex items-center gap-2">
        <input type="checkbox" checked={item.done} disabled={busy} onChange={(event) => tick(event.target.checked)} />
        {item.text}
      </label>
      <form className="flex flex-wrap items-center gap-2" onSubmit={rename}>
        <input
          aria-label={`Text of ${item.text}`}
          className="input w-auto min-w-40 flex-1"
          required
          maxLength={200}
          disabled={busy}
          value={draft ?? item.text}
          onChange={(event) => setDraft(event.target.value)}
        />
        <button className="button-quiet" aria-label={`Save the text of ${item.text}`} disabled={busy || draft === null}>
          Save
        </button>
      </form>
      <div className="flex flex-wrap gap-2">
        <button className="button-quiet" aria-label={`Move ${item.text} up`} disabled={busy || first} onClick={() => move(above)}>
          Up
        </button>
        <button className="button-quiet" aria-label={`Move ${item.text} down`} disabled={busy || last} onClick={() => move(below)}>
          Down
        </button>
        <Ask
          key={asked}
          label="Delete"
          name={`Delete the item ${item.text}`}
          question={`Delete the item ${item.text}? This cannot be undone.`}
          yes="Yes, delete"
          no="Keep it"
          disabled={busy}
          onYes={remove}
        />
      </div>
    </li>
  );
}
