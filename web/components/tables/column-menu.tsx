"use client";

import { useId, useState } from "react";
import { Ask } from "@/components/ask";
import { api, type Book, type BookTable, type TableColumn, type TableView } from "@/lib/api";
import type { BookAct } from "./use-book";
import { ColumnForm } from "./column-form";
import { Talk } from "@/components/talk";

type Props = {
  book: Book;
  table: BookTable;
  view: TableView;
  column: TableColumn;
  /** Every column in the view's order. */
  order: TableColumn[];
  act: BookAct;
  files: boolean;
};

/** A column's header: its name opens the menu of what the column can do. The name column cannot be moved or removed. */
export function ColumnMenu({ book, table, view, column, order, act, files }: Props) {
  const [open, setOpen] = useState(false);
  const [title, setTitle] = useState(column.title);
  const [changing, setChanging] = useState(false);
  const id = useId();
  const isName = column.id === table.columns[0].id;
  const index = order.findIndex((item) => item.id === column.id);
  const hidden = (view.options.hidden as string[] | undefined) ?? [];
  const sorts = (view.options.sort as { column: string; dir: string }[] | undefined) ?? [];
  const sorted = sorts.find((item) => item.column === column.id)?.dir;

  // The view keeps its other options; saving replaces them all, so these are sent with the change.
  function saveView(options: Record<string, unknown>, done: string) {
    return act(() => api("POST", `/api/views/${view.id}`, { options: { ...view.options, ...options } }), done);
  }

  // The view's order is the table's order with two columns swapped.
  function moveBy(step: number) {
    const ids = order.map((item) => item.id);
    const at = index + step;
    [ids[index], ids[at]] = [ids[at], ids[index]];
    return saveView({ order: ids }, `Moved ${column.title}.`);
  }

  return (
    <div className="relative">
      <button type="button" className="button-quiet min-h-9 max-w-full px-2 py-1 font-medium" aria-expanded={open} aria-controls={id} onClick={() => setOpen(!open)}>
        {column.title}
      </button>
      {open && (
        <div id={id} role="group" aria-label={`Options for ${column.title}`} className="absolute top-full left-0 z-20 mt-1 flex w-80 max-w-[90vw] flex-col gap-3 rounded-lg border border-border bg-surface p-3 text-left font-normal">
          <form
            className="flex flex-col gap-2"
            onSubmit={async (event) => {
              event.preventDefault();
              await act(() => api("POST", `/api/columns/${column.id}`, { title: title.trim() }), `Renamed the column to ${title.trim()}.`);
            }}
          >
            <label className="flex flex-col gap-1">
              Name
              <input className="input" required maxLength={200} value={title} onChange={(event) => setTitle(event.target.value)} />
              <Talk />
            </label>
            <button className="button-quiet self-start" disabled={title.trim() === ""}>
              Rename
            </button>
          </form>
          <button type="button" className="button-quiet self-start" aria-expanded={changing} onClick={() => setChanging(!changing)}>
            Change the kind or options
          </button>
          {changing && <ColumnForm book={book} table={table} column={column} act={act} files={files} onDone={() => setChanging(false)} />}
          <div className="flex flex-wrap gap-2">
            <button type="button" className="button-quiet" aria-pressed={hidden.includes(column.id)} disabled={isName} onClick={() => saveView({ hidden: [...hidden, column.id] }, `Hid ${column.title}.`)}>
              Hide
            </button>
            <button type="button" className="button-quiet" aria-pressed={sorted === "asc"} onClick={() => saveView({ sort: [{ column: column.id, dir: "asc" }] }, `Sorted by ${column.title}, A to Z.`)}>
              Sort A to Z
            </button>
            <button type="button" className="button-quiet" aria-pressed={sorted === "desc"} onClick={() => saveView({ sort: [{ column: column.id, dir: "desc" }] }, `Sorted by ${column.title}, Z to A.`)}>
              Sort Z to A
            </button>
            {sorted && (
              <button type="button" className="button-quiet" onClick={() => saveView({ sort: [] }, "Stopped sorting.")}>
                Stop sorting
              </button>
            )}
            <button type="button" className="button-quiet" disabled={index <= 1} onClick={() => moveBy(-1)}>
              Move left
            </button>
            <button type="button" className="button-quiet" disabled={isName || index >= order.length - 1} onClick={() => moveBy(1)}>
              Move right
            </button>
          </div>
          {!isName && (
            <Ask
              label="Remove this column"
              question={`Remove ${column.title}? Its values are lost, and so are the totals that use it.`}
              yes="Remove the column"
              no="Keep it"
              disabled={false}
              onYes={() => act(() => api("DELETE", `/api/columns/${column.id}`), `Removed ${column.title}.`)}
            />
          )}
        </div>
      )}
    </div>
  );
}
