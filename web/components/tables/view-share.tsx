"use client";

import { useId, useState } from "react";
import { Ask } from "@/components/ask";
import { api, type BookTable, type TableView, type ViewLink } from "@/lib/api";
import { orderedColumns } from "@/lib/tables";
import type { BookAct } from "./use-book";

const SEES = "Anyone with the link can read this view without signing in. They see only the columns checked here, with names for people and never an email address, and no comments, history or files.";

/** The public link of a view and the columns it shows to others. Only an owner makes or stops the link. */
export function ViewShare({ table, view, act }: { table: BookTable; view: TableView; act: BookAct }) {
  const heading = useId();
  const [link, setLink] = useState("");
  const [copied, setCopied] = useState("");
  // The columns the owner is checking, until they are saved. Null when nothing is changed.
  const [picked, setPicked] = useState<string[] | null>(null);
  const shared = view.shared;
  const chosen = picked ?? shared ?? [];

  async function make() {
    setCopied("");
    await act(async () => {
      setLink((await api<ViewLink>("POST", `/api/views/${view.id}/share`)).link);
    }, shared ? "Made a new link. The old one no longer works." : "Made the link.");
  }

  async function stop() {
    if (await act(() => api("DELETE", `/api/views/${view.id}/share`), "Stopped sharing the view.")) setLink("");
  }

  async function save() {
    const columns = orderedColumns(table, view)
      .map((column) => column.id)
      .filter((id) => chosen.includes(id));
    if (await act(() => api("POST", `/api/views/${view.id}/share/columns`, { columns }), "Saved the public columns.")) setPicked(null);
  }

  async function copy() {
    try {
      await navigator.clipboard.writeText(link);
      setCopied("Copied.");
    } catch {
      setCopied("Could not copy. Select the link and copy it yourself.");
    }
  }

  return (
    <section aria-labelledby={heading} className="flex max-w-xl flex-col gap-4">
      <h3 id={heading} className="text-base">
        Public link
      </h3>
      <p>{SEES}</p>
      {link && (
        <div className="panel flex flex-col gap-3">
          <label className="flex flex-col gap-1">
            Link to this view
            <input className="input" readOnly value={link} onFocus={(event) => event.target.select()} />
          </label>
          <p className="text-sm text-muted">The link is shown only now.</p>
          <button type="button" className="button-quiet self-start" onClick={copy}>
            Copy the link
          </button>
          {copied && <p role="status">{copied}</p>}
        </div>
      )}
      {shared === null ? (
        <>
          <p>This view is not public.</p>
          <p className="text-sm text-muted">The link keeps the columns the view shows at the time it is made. A column added later is not public until it is checked here.</p>
          <div>
            <button type="button" className="button" onClick={make}>
              Make the link
            </button>
          </div>
        </>
      ) : (
        <>
          <fieldset className="flex flex-col gap-2">
            <legend className="font-medium">Public columns</legend>
            {table.columns.map((column) => (
              <label key={column.id} className="flex items-center gap-2">
                <input
                  type="checkbox"
                  className="size-5 accent-accent"
                  checked={chosen.includes(column.id)}
                  onChange={(event) => setPicked(event.target.checked ? [...chosen, column.id] : chosen.filter((id) => id !== column.id))}
                />
                {column.title}
              </label>
            ))}
          </fieldset>
          <div>
            <button type="button" className="button-quiet" disabled={picked === null} onClick={save}>
              Save the public columns
            </button>
          </div>
          <p>The link is on. Its address is not shown again.</p>
          <div className="flex flex-col gap-1">
            <div>
              <button type="button" className="button" onClick={make}>
                Make a new link
              </button>
            </div>
            <p className="text-sm text-muted">The old link stops working.</p>
          </div>
          <Ask label="Stop sharing" question="Stop sharing this view? Its link stops working." yes="Yes, stop" no="Keep sharing" disabled={false} onYes={stop} />
        </>
      )}
    </section>
  );
}

/** For members: whether a view is public, and which of its columns are. */
export function PublicNote({ table, view }: { table: BookTable; view: TableView }) {
  const shared = view.shared;
  if (shared === null) return null;
  const names = table.columns.filter((column) => shared.includes(column.id)).map((column) => column.title);
  return <p className="text-sm">Public: anyone with the link can read this view, with the columns {names.length > 0 ? names.join(", ") : "none"}.</p>;
}
