"use client";

import { useState } from "react";
import type { Note } from "@/lib/api";
import type { Act } from "./act";
import { DeleteButton } from "./delete-button";
import { Talk } from "@/components/talk";

const KINDS = { memory: "Memory", note: "Note", draft: "Email draft" };

function Entry({ note, busy, act }: { note: Note; busy: boolean; act: Act }) {
  const [text, setText] = useState(note.content);
  return (
    <li className="py-3">
      <label className="flex flex-col gap-1">
        <span className="text-sm text-muted">
          {KINDS[note.kind]}
          {note.from_others && ", written after reading text from others. Saving it marks it as yours."}
        </span>
        <textarea className="input py-2" rows={3} maxLength={10000} value={text} onChange={(e) => setText(e.target.value)} />
        <Talk />
      </label>
      <div className="mt-2 flex flex-wrap gap-3">
        <button className="button-quiet" disabled={busy || !text.trim()} onClick={() => act(`notes/${note.id}`, { content: text })}>
          Save<span className="sr-only">: {note.content}</span>
        </button>
        <DeleteButton what={note.content} busy={busy} onDelete={() => act(`notes/${note.id}/delete`)} />
      </div>
    </li>
  );
}

export function Notes({ notes, busy, act }: { notes: Note[]; busy: boolean; act: Act }) {
  const [text, setText] = useState("");
  const [kind, setKind] = useState<Note["kind"]>("memory");
  return (
    <section aria-labelledby="notes" className="mt-10">
      <h2 id="notes">Memory and notes</h2>
      <p className="mt-2 text-muted">The assistant reads memory at the start of each new chat.</p>
      <ul className="mt-2 divide-y divide-border">
        {notes.map((note) => (
          <Entry key={`${note.id} ${note.content} ${note.from_others}`} note={note} busy={busy} act={act} />
        ))}
      </ul>
      <form
        className="panel mt-3 flex flex-col gap-3"
        onSubmit={async (event) => {
          event.preventDefault();
          if (await act("notes", { kind, content: text })) setText("");
        }}
      >
        <label className="flex flex-col gap-1">
          Kind
          <select className="input" value={kind} onChange={(e) => setKind(e.target.value as Note["kind"])}>
            {Object.entries(KINDS).map(([value, name]) => (
              <option key={value} value={value}>
                {name}
              </option>
            ))}
          </select>
        </label>
        <label className="flex flex-col gap-1">
          New entry
          <textarea className="input py-2" rows={2} maxLength={10000} required value={text} onChange={(e) => setText(e.target.value)} />
          <Talk />
        </label>
        <button className="button self-start" disabled={busy}>
          Add
        </button>
      </form>
    </section>
  );
}
