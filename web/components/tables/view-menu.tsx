"use client";

import { useRouter } from "next/navigation";
import { type FormEvent, useId, useState } from "react";
import { Ask } from "@/components/ask";
import { api, type Book, type BookTable, type TableView } from "@/lib/api";
import { groupable } from "@/lib/table-views";
import { contextOf, orderedColumns } from "@/lib/tables";
import { NewView } from "./view-form";
import { ViewShare } from "./view-share";
import type { BookAct } from "./use-book";
import { Talk } from "@/components/talk";

const HEIGHTS = [
  ["short", "Short"],
  ["medium", "Medium"],
  ["tall", "Tall"],
];

/**
 * The settings of the open view: its name, its place among the views, the columns it shows and their order, and for a
 * grid its grouping and row height. A new view is made here too. Viewers see none of it.
 */
export function ViewMenu({ book, table, view, act }: { book: Book; table: BookTable; view: TableView; act: BookAct }) {
  const router = useRouter();
  const panel = useId();
  const [open, setOpen] = useState(false);
  const [title, setTitle] = useState(view.title);
  if (book.role === "viewer") return null;

  const ctx = contextOf(book, Intl.DateTimeFormat().resolvedOptions().timeZone);
  const views = table.views;
  const at = views.findIndex((item) => item.id === view.id);
  const hidden = (view.options.hidden as string[] | undefined) ?? [];
  const ordered = orderedColumns(table, view);
  const name = table.columns[0].id;

  // The view keeps its other options; saving replaces them all, so every option is sent with the change.
  function saveView(options: Record<string, unknown>, done: string) {
    return act(() => api("POST", `/api/views/${view.id}`, { options: { ...view.options, ...options } }), done);
  }

  // The order is the view's columns with two swapped. The name column always stays first.
  function moveOrder(index: number, step: number) {
    const ids = ordered.map((column) => column.id);
    const to = index + step;
    [ids[index], ids[to]] = [ids[to], ids[index]];
    return saveView({ order: ids }, `Moved ${ordered[index].title}.`);
  }

  function rename(event: FormEvent) {
    event.preventDefault();
    void act(() => api("POST", `/api/views/${view.id}`, { title: title.trim() }), `Renamed the view to ${title.trim()}.`);
  }

  return (
    <div className="flex flex-col gap-3">
      <button type="button" className="button-quiet self-start" aria-expanded={open} aria-controls={panel} onClick={() => setOpen(!open)}>
        Change this view
      </button>
      {open && (
        <div id={panel} className="panel flex flex-col gap-6 p-4">
          <form className="flex flex-wrap items-end gap-2" onSubmit={rename}>
            <label className="flex flex-col gap-1">
              View name
              <input className="input" required maxLength={200} value={title} onChange={(event) => setTitle(event.target.value)} />
              <Talk />
            </label>
            <button className="button-quiet" disabled={title.trim() === ""}>
              Rename the view
            </button>
          </form>
          <div className="flex flex-wrap gap-2">
            <button
              type="button"
              className="button-quiet"
              onClick={() => void act(() => api<TableView>("POST", `/api/views/${view.id}/copy`).then((made) => router.push(`/tables/${book.id}?table=${table.id}&view=${made.id}`)), "Copied the view.")}
            >
              Copy this view
            </button>
            <button type="button" className="button-quiet" disabled={at === 0} onClick={() => void act(() => api("POST", `/api/views/${view.id}/move`, { before: views[at - 1].id }), "Moved the view left.")}>
              Move the view left
            </button>
            <button
              type="button"
              className="button-quiet"
              disabled={at >= views.length - 1}
              onClick={() => void act(() => api("POST", `/api/views/${view.id}/move`, { before: views[at + 2]?.id ?? null }), "Moved the view right.")}
            >
              Move the view right
            </button>
          </div>
          <fieldset className="flex flex-col gap-2">
            <legend className="font-medium">Columns shown</legend>
            {table.columns.map((column) => (
              <label key={column.id} className="flex items-center gap-2">
                <input
                  type="checkbox"
                  className="size-5 accent-accent"
                  checked={column.id === name || !hidden.includes(column.id)}
                  disabled={column.id === name}
                  onChange={(event) =>
                    void saveView({ hidden: event.target.checked ? hidden.filter((id) => id !== column.id) : [...hidden, column.id] }, `${event.target.checked ? "Showed" : "Hid"} ${column.title}.`)
                  }
                />
                {column.title}
              </label>
            ))}
          </fieldset>
          <div className="flex flex-col gap-2">
            <p className="font-medium">Order of columns</p>
            {ordered.map((column, index) => (
              <div key={column.id} className="flex flex-wrap items-center gap-2">
                <span className="min-w-32 flex-1">{column.title}</span>
                <button type="button" className="button-quiet" aria-label={`Move ${column.title} up`} disabled={index <= 1} onClick={() => void moveOrder(index, -1)}>
                  Up
                </button>
                <button
                  type="button"
                  className="button-quiet"
                  aria-label={`Move ${column.title} down`}
                  disabled={index === 0 || index >= ordered.length - 1}
                  onClick={() => void moveOrder(index, 1)}
                >
                  Down
                </button>
              </div>
            ))}
          </div>
          {view.kind === "grid" && (
            <div className="flex flex-wrap items-end gap-3">
              <label className="flex flex-col gap-1">
                Group rows by
                <select
                  className="input w-auto"
                  value={(view.options.group as string | undefined) ?? ""}
                  onChange={(event) => void saveView({ group: event.target.value || undefined }, event.target.value ? "Grouped the rows." : "Stopped grouping.")}
                >
                  <option value="">No grouping</option>
                  {table.columns.filter(groupable).map((column) => (
                    <option key={column.id} value={column.id}>
                      {column.title}
                    </option>
                  ))}
                </select>
              </label>
              <label className="flex flex-col gap-1">
                Row height
                <select className="input w-auto" value={(view.options.height as string | undefined) ?? "medium"} onChange={(event) => void saveView({ height: event.target.value }, "Changed the row height.")}>
                  {HEIGHTS.map(([value, words]) => (
                    <option key={value} value={value}>
                      {words}
                    </option>
                  ))}
                </select>
              </label>
            </div>
          )}
          {book.role === "owner" && <ViewShare table={table} view={view} act={act} />}
          <Ask
            label="Remove this view"
            question={`Remove ${view.title}? Its filter, sort and settings are lost.`}
            yes="Remove the view"
            no="Keep it"
            disabled={views.length < 2}
            onYes={() => act(() => api("DELETE", `/api/views/${view.id}`), `Removed ${view.title}.`).then((worked) => worked && router.replace(`/tables/${book.id}?table=${table.id}`))}
          />
          <NewView book={book} table={table} ctx={ctx} act={act} />
        </div>
      )}
    </div>
  );
}
