"use client";

import { type FormEvent, useId, useState } from "react";
import { api, type Book } from "@/lib/api";
import type { BookAct } from "./use-book";

/**
 * Keeps this book as a template of the team: its tables, columns, views and forms are copied, and its rows when the box is
 * ticked. People, files, comments, history and public links are never copied. Viewers see nothing here.
 */
export function SaveTemplate({ book, act }: { book: Book; act: BookAct }) {
  const panel = useId();
  const [open, setOpen] = useState(false);
  const [rows, setRows] = useState(false);
  const [busy, setBusy] = useState(false);
  if (book.role === "viewer") return null;

  async function save(event: FormEvent) {
    event.preventDefault();
    setBusy(true);
    const saved = await act(() => api("POST", `/api/books/${book.id}/template`, { rows }), `Saved ${book.title} as a template.`);
    setBusy(false);
    if (saved) {
      setOpen(false);
      setRows(false);
    }
  }

  return (
    <div className="flex flex-col gap-3">
      <button type="button" className="button-quiet self-start" aria-expanded={open} aria-controls={panel} onClick={() => setOpen(!open)}>
        Save as template
      </button>
      {open && (
        <form id={panel} aria-label="Save as template" className="panel flex max-w-xl flex-col gap-3 p-4" onSubmit={save}>
          <p>New books of the team can start from this one. Its tables, columns, views and forms are copied. People, files, comments, history and public links are not.</p>
          <label className="flex items-center gap-2">
            <input type="checkbox" className="size-5 accent-accent" checked={rows} onChange={(event) => setRows(event.target.checked)} />
            Keep the rows
          </label>
          <div>
            <button className="button" disabled={busy}>
              Save the template
            </button>
          </div>
        </form>
      )}
    </div>
  );
}
