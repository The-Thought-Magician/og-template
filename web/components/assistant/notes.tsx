"use client";

import { useState } from "react";
import { Empty } from "@/components/empty";
import { Icon } from "@/components/icon";
import { SidePanel } from "@/components/side-panel";
import { Talk } from "@/components/talk";
import type { Note } from "@/lib/api";
import type { Act } from "./act";
import { DeleteButton } from "./delete-button";

const KINDS = { memory: "Memory", note: "Note", draft: "Email draft" };

/** One entry, in the panel it opens in: its words, its save, and its delete. */
function Entry({ note, busy, act }: { note: Note; busy: boolean; act: Act }) {
  const [text, setText] = useState(note.content);
  return (
    <div className="flex flex-col gap-3">
      <label className="field">
        <span className="text-xs text-muted">
          {KINDS[note.kind]}
          {note.from_others && ", written after reading text from others. Saving it marks it as yours."}
        </span>
        <textarea className="input py-2" rows={6} maxLength={10000} value={text} onChange={(e) => setText(e.target.value)} />
        <Talk />
      </label>
      <div className="flex flex-wrap gap-3">
        <button className="button" disabled={busy || !text.trim()} onClick={() => act(`notes/${note.id}`, { content: text })}>
          Save<span className="sr-only">: {note.content}</span>
        </button>
        <DeleteButton what={note.content} busy={busy} onDelete={() => act(`notes/${note.id}/delete`)} />
      </div>
    </div>
  );
}

/** The memory and notes the assistant reads. An entry opens in a panel; a new one is made in another. */
export function Notes({ notes, busy, act }: { notes: Note[]; busy: boolean; act: Act }) {
  const [text, setText] = useState("");
  const [kind, setKind] = useState<Note["kind"]>("memory");
  const [making, setMaking] = useState(false);
  const [opened, setOpened] = useState<string | null>(null);
  // Gone when the entry was deleted, so its panel closes with it.
  const chosen = notes.find((note) => note.id === opened);
  return (
    <section aria-labelledby="notes" className="flex flex-col gap-3">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <h2 id="notes" className="text-base">
          Memory and notes
        </h2>
        <button type="button" className="button" onClick={() => setMaking(true)}>
          <Icon name="plus" />
          New entry
        </button>
      </div>
      <p className="text-muted">The assistant reads memory at the start of each new chat.</p>
      {notes.length === 0 && <Empty icon="bot" title="Nothing is saved yet." />}
      {notes.length > 0 && (
        <ul className="list">
          {notes.map((note) => (
            <li key={note.id}>
              <button type="button" className="list-row items-start" onClick={() => setOpened(note.id)}>
                <span className="min-w-0 flex-1">
                  <span className="block text-xs text-muted">{KINDS[note.kind]}</span>
                  <span className="line-clamp-2 block whitespace-pre-wrap">{note.content}</span>
                </span>
              </button>
            </li>
          ))}
        </ul>
      )}
      <SidePanel title={chosen ? KINDS[chosen.kind] : "Memory"} open={chosen !== undefined} onClose={() => setOpened(null)}>
        {chosen && <Entry key={`${chosen.id} ${chosen.content} ${chosen.from_others}`} note={chosen} busy={busy} act={act} />}
      </SidePanel>
      <SidePanel title="New entry" open={making} onClose={() => setMaking(false)}>
        <form
          className="flex flex-col gap-4"
          onSubmit={async (event) => {
            event.preventDefault();
            if (!(await act("notes", { kind, content: text }))) return;
            setText("");
            setMaking(false);
          }}
        >
          <label className="field">
            Kind
            <select className="input" value={kind} onChange={(e) => setKind(e.target.value as Note["kind"])}>
              {Object.entries(KINDS).map(([value, name]) => (
                <option key={value} value={value}>
                  {name}
                </option>
              ))}
            </select>
          </label>
          <label className="field">
            New entry
            <textarea className="input py-2" rows={6} maxLength={10000} required value={text} onChange={(e) => setText(e.target.value)} />
            <Talk />
          </label>
          <div>
            <button className="button" disabled={busy}>
              Add
            </button>
          </div>
        </form>
      </SidePanel>
    </section>
  );
}
