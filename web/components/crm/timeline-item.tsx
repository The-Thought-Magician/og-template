"use client";

import Link from "next/link";
import { useState } from "react";
import { Ask } from "@/components/ask";
import { Time } from "@/components/time";
import { type Crm, type CrmEntry, crmApi, type CrmEntryKind } from "@/lib/api";
import { daysText } from "@/lib/crm";
import { fromZoned, zonedInput } from "@/lib/tables";
import type { Act } from "./use-act";

const WORDS: Record<CrmEntryKind, string> = { note: "Note", call: "Call", email: "Email", meeting: "Meeting", stage: "Stage", joined: "Joined" };
const WRITTEN = ["note", "call", "email", "meeting"];

/** One line of a timeline. A note, call, email or meeting can be changed and removed by its writer or the owner. */
export function TimelineItem({ crm, row, entry, busy, act }: { crm: Crm; row: string; entry: CrmEntry; busy: boolean; act: Act }) {
  const zone = Intl.DateTimeFormat().resolvedOptions().timeZone;
  const [changing, setChanging] = useState(false);
  const [text, setText] = useState(entry.text);
  const [when, setWhen] = useState(() => zonedInput(entry.at, zone));
  const editable = WRITTEN.includes(entry.kind) && crm.role !== "viewer";

  async function save(event: React.FormEvent) {
    event.preventDefault();
    if (await act(() => crmApi.changeEntry(crm.id, entry.id, { text: text.trim(), when: fromZoned(when, zone) }), "Saved the line.")) setChanging(false);
  }

  return (
    <li className="panel flex flex-col gap-2 p-4 text-sm">
      <p className="flex flex-wrap items-center gap-x-3 gap-y-1 text-muted">
        <span className="font-medium text-foreground">{WORDS[entry.kind]}</span>
        <Time at={entry.at} />
        <span>by {entry.by}</span>
        {entry.row.id !== row && (
          <Link href={`/crm/${crm.id}/${entry.row.id}`} className="link">
            On {entry.row.name}
          </Link>
        )}
      </p>
      {changing ? (
        <form aria-label="Change the line" className="flex flex-col gap-3" onSubmit={save}>
          <label className="flex flex-col gap-1">
            What happened
            <textarea className="input min-h-20" required={entry.kind !== "meeting"} maxLength={20000} value={text} onChange={(event) => setText(event.target.value)} />
          </label>
          <label className="flex flex-col gap-1">
            When
            <input className="input" type="datetime-local" required value={when} onChange={(event) => setWhen(event.target.value)} />
          </label>
          <div className="flex flex-wrap gap-3">
            <button className="button" disabled={busy}>
              Save the line
            </button>
            <button type="button" className="button-quiet" onClick={() => setChanging(false)}>
              Keep it as it was
            </button>
          </div>
        </form>
      ) : (
        <>
          <p className="break-words">
            {entry.text}
            {entry.days !== null && <span className="text-muted"> after {daysText(entry.days)} in the last stage</span>}
          </p>
          {editable && (
            <div className="flex flex-wrap gap-3">
              <button type="button" className="button-quiet min-h-11" aria-label={`Change the line from ${entry.by}`} disabled={busy} onClick={() => setChanging(true)}>
                Change
              </button>
              <Ask
                label="Remove"
                name={`Remove the line from ${entry.by}`}
                question="Remove this line from the timeline? It cannot be brought back."
                yes="Remove the line"
                no="Keep it"
                disabled={busy}
                onYes={() => act(() => crmApi.removeEntry(crm.id, entry.id), "Removed the line.")}
              />
            </div>
          )}
        </>
      )}
    </li>
  );
}
