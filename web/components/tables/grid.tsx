"use client";

import Link from "next/link";
import { useEffect, useRef, useState, type ClipboardEvent, type KeyboardEvent } from "react";
import { Ask } from "@/components/ask";
import { Here, usePresence } from "@/components/presence";
import { Icon } from "@/components/icon";
import { useSession } from "@/components/session";
import { api, type Book, type BookTable, type TableColumn, type TableRow, type TableView } from "@/lib/api";
import { editorOf, gridWords } from "@/lib/presence";
import { cellText, counted, type Context, copyText, fromTsv, isEmpty, isWorkedOut, KIND_NAMES, orderedColumns, parseText, rowHeightOf, shownColumns, toTsv, widthOf, WIDTH_LIMITS } from "@/lib/tables";
import { ColumnMenu } from "./column-menu";
import { Editor } from "./editors";
import { LinkNames } from "./link-names";
import type { BookAct } from "./use-book";

/** Rows drawn above and below the screen, so that scrolling does not show gaps. */
const OVERSCAN = 10;
/** The most rows one change may hold, as the server allows. */
export const CHANGE_ROWS = 500;

type Cell = { row: number; column: number };
type Edits = { id: string; cells: Record<string, unknown> }[];

export type GridProps = {
  book: Book;
  table: BookTable;
  view: TableView;
  ctx: Context;
  rows: TableRow[];
  total: number;
  hasMore: boolean;
  act: BookAct;
  edit: (edits: Edits, done?: string, shows?: boolean) => Promise<boolean>;
  remove: (ids: string[], done?: string) => Promise<boolean>;
  add: (count: number) => Promise<boolean>;
  move: (id: string, before: string | null) => Promise<boolean>;
  reload: () => void;
  more: () => void;
  /** Opens a row in the row panel. Viewers can open rows too. */
  open: (id: string) => void;
  /** The address of a row's own page, when the grid is shown where such pages exist, such as a CRM. */
  record?: (id: string) => string;
};

/**
 * The rows of a table as a grid. Only the rows near the screen are drawn. Arrow keys move, Enter or a typed
 * key edits, Escape cancels, Tab moves on, Delete clears; a block is copied and pasted as tab-separated text.
 */
export function Grid(props: GridProps) {
  const { book, table, view, ctx, rows, total, hasMore, act, edit, remove, add, move, reload, more, open, record } = props;
  const { config } = useSession();
  const { people, place } = usePresence();
  // A viewer reads the table and changes nothing: no edits, no rows, no column or view controls.
  const member = book.role !== "viewer";
  const columns = shownColumns(table, view);
  const ordered = orderedColumns(table, view);
  const height = rowHeightOf(view);
  const [active, setActive] = useState<Cell>({ row: 0, column: 0 });
  // The other corner of the selected block. The block runs from here to the active cell.
  const [anchor, setAnchor] = useState<Cell>({ row: 0, column: 0 });
  const [editing, setEditing] = useState<{ cell: Cell; typed?: string } | null>(null);
  const [picked, setPicked] = useState<Set<string>>(() => new Set());
  const [note, setNote] = useState("");
  const [span, setSpan] = useState({ first: 0, last: 40 });
  const body = useRef<HTMLTableSectionElement>(null);
  const cells = useRef(new Map<string, HTMLTableCellElement>());
  // Set when the active cell should take the focus after the next draw.
  const wanted = useRef(false);

  // The cell that is active, kept inside the rows and columns that exist now.
  const current: Cell = { row: Math.min(active.row, Math.max(rows.length - 1, 0)), column: Math.min(active.column, columns.length - 1) };
  const area = block();

  useEffect(() => {
    function place() {
      // The rows above the top of the screen are scrolled past; the table's top is where its first row starts.
      const offset = Math.max(0, -body.current!.getBoundingClientRect().top);
      const first = Math.max(0, Math.floor(offset / height) - OVERSCAN);
      setSpan({ first, last: first + Math.ceil(window.innerHeight / height) + 2 * OVERSCAN });
    }
    place();
    window.addEventListener("scroll", place, { passive: true });
    window.addEventListener("resize", place);
    return () => {
      window.removeEventListener("scroll", place);
      window.removeEventListener("resize", place);
    };
  }, [height]);

  function keyOf(cell: Cell) {
    return `${rows[cell.row]?.id}/${columns[cell.column]?.id}`;
  }

  useEffect(() => {
    if (!wanted.current || editing) return;
    wanted.current = false;
    cells.current.get(keyOf(current))?.focus();
  });

  // The active row is always drawn, even when the screen shows other rows.
  const first = Math.min(span.first, current.row);
  const last = Math.max(span.last, current.row + 1);
  const visible = rows.slice(first, last);

  function go(cell: Cell, keep = false) {
    setActive(cell);
    if (!keep) setAnchor(cell);
    wanted.current = true;
  }

  function clamp(cell: Cell, dr: number, dc: number): Cell {
    return {
      row: Math.min(Math.max(cell.row + dr, 0), rows.length - 1),
      column: Math.min(Math.max(cell.column + dc, 0), columns.length - 1),
    };
  }

  function block(): { top: number; bottom: number; left: number; right: number } {
    return {
      top: Math.min(anchor.row, current.row),
      bottom: Math.max(anchor.row, current.row),
      left: Math.min(anchor.column, current.column),
      right: Math.max(anchor.column, current.column),
    };
  }

  function startEdit(cell: Cell, typed?: string) {
    if (!member) return;
    const column = columns[cell.column];
    if (isWorkedOut(column.kind)) {
      setNote("This value is worked out and cannot be edited.");
      return;
    }
    setNote("");
    go(cell);
    setEditing({ cell, typed });
  }

  function commit(value: unknown, step?: [number, number]) {
    const { cell } = editing!;
    const row = rows[cell.row];
    const column = columns[cell.column];
    setEditing(null);
    if (step) go(clamp(cell, step[0], step[1]));
    else go(cell);
    // A value that is the same as before is not sent.
    if (JSON.stringify(value ?? null) === JSON.stringify(row.cells[column.id] ?? null)) return;
    void edit([{ id: row.id, cells: { [column.id]: value } }], "", column.kind !== "link");
  }

  function cancel() {
    setEditing(null);
    wanted.current = true;
  }

  // Clears every editable cell of the block. Links and files change in their own editors.
  function clear() {
    if (!member) return;
    const { top, bottom, left, right } = block();
    const edits: Edits = [];
    for (let row = top; row <= Math.min(bottom, top + CHANGE_ROWS - 1); row++) {
      const cells: Record<string, unknown> = {};
      for (let column = left; column <= right; column++) {
        const kind = columns[column].kind;
        if (!isWorkedOut(kind) && kind !== "link" && kind !== "file") cells[columns[column].id] = null;
      }
      if (Object.keys(cells).length) edits.push({ id: rows[row].id, cells });
    }
    if (edits.length === 0) {
      setNote("Nothing in this block can be cleared here.");
      return;
    }
    void edit(edits, `Cleared ${counted(edits.length, "row", "rows")}.`);
  }

  function onKeyDown(event: KeyboardEvent<HTMLTableElement>) {
    // Keys typed into an editor or a header control are theirs; only a focused cell moves the grid.
    if (rows.length === 0 || (event.target as HTMLElement).tagName !== "TD") return;
    const { key, shiftKey, ctrlKey, metaKey, altKey } = event;
    const steps: Record<string, [number, number]> = { ArrowUp: [-1, 0], ArrowDown: [1, 0], ArrowLeft: [0, -1], ArrowRight: [0, 1], Tab: shiftKey ? [0, -1] : [0, 1] };
    if (key in steps) {
      event.preventDefault();
      go(clamp(current, ...steps[key]), key.startsWith("Arrow") && shiftKey);
    } else if (key === "Enter" || key === "F2") {
      event.preventDefault();
      startEdit(current);
    } else if (key === "Escape") {
      setAnchor(current);
    } else if (key === "Delete" || key === "Backspace") {
      event.preventDefault();
      clear();
    } else if (key.length === 1 && !ctrlKey && !metaKey && !altKey) {
      event.preventDefault();
      startEdit(current, key);
    }
  }

  function onCopy(event: ClipboardEvent<HTMLTableElement>) {
    if ((event.target as HTMLElement).tagName !== "TD") return;
    const { top, bottom, left, right } = block();
    const lines: string[][] = [];
    for (let row = top; row <= bottom; row++) {
      lines.push(columns.slice(left, right + 1).map((column) => copyText(column, rows[row].cells[column.id], ctx)));
    }
    event.preventDefault();
    event.clipboardData.setData("text/plain", toTsv(lines));
  }

  // A paste fills the block from the active cell. A text that does not read in its column changes nothing.
  async function onPaste(event: ClipboardEvent<HTMLTableElement>) {
    if (!member || (event.target as HTMLElement).tagName !== "TD") return;
    event.preventDefault();
    const lines = fromTsv(event.clipboardData.getData("text/plain"));
    const fit = Math.min(lines.length, CHANGE_ROWS, rows.length - current.row);
    const left = lines.length - fit;
    const edits: Edits = [];
    let skipped = 0;
    for (let line = 0; line < fit; line++) {
      const cells: Record<string, unknown> = {};
      for (let index = 0; index < lines[line].length && current.column + index < columns.length; index++) {
        const column = columns[current.column + index];
        if (isWorkedOut(column.kind) || column.kind === "link" || column.kind === "file") {
          skipped++;
          continue;
        }
        const parsed = parseText(column, lines[line][index], ctx);
        if ("error" in parsed) {
          setNote(`Row ${line + 1}, ${column.title}: ${parsed.error}`);
          return;
        }
        cells[column.id] = parsed.value;
      }
      if (Object.keys(cells).length) edits.push({ id: rows[current.row + line].id, cells });
    }
    if (edits.length === 0) {
      setNote("Nothing could be pasted here.");
      return;
    }
    const pasted = edits.reduce((sum, item) => sum + Object.keys(item.cells).length, 0);
    const messages = [
      skipped ? `${counted(skipped, "cell", "cells")} cannot take a paste and ${skipped === 1 ? "was" : "were"} left out.` : "",
      left ? `${counted(left, "row", "rows")} did not fit and ${left === 1 ? "was" : "were"} left out.` : "",
    ];
    setNote(messages.filter(Boolean).join(" "));
    await edit(edits, `Pasted ${counted(pasted, "cell", "cells")}.`);
  }

  function resize(column: TableColumn, width: number) {
    const widths = (view.options.widths as Record<string, number> | undefined) ?? {};
    const next = Math.min(Math.max(width, WIDTH_LIMITS.min), WIDTH_LIMITS.max);
    void act(() => api("POST", `/api/views/${view.id}`, { options: { ...view.options, widths: { ...widths, [column.id]: next } } }));
  }

  // Where this person is, for the others of the book. Cleared when the grid goes.
  const rowId = rows.length ? rows[current.row].id : undefined;
  const columnId = columns[current.column]?.id;
  useEffect(() => {
    place({ kind: "book", id: book.id, row: rowId, column: rowId ? columnId : undefined, editing: editing !== null });
    return () => place(null);
  }, [place, book.id, rowId, columnId, editing]);

  const sorts = (view.options.sort as { column: string; dir: string }[] | undefined) ?? [];
  const sortOf = (column: TableColumn) => sorts.find((item) => item.column === column.id)?.dir;
  const selectedRows = rows.filter((row) => picked.has(row.id));
  // The select-and-open column, then one for each shown column.
  const cols = columns.length + 1;

  return (
    <div className="flex min-h-0 flex-1 flex-col gap-3">
      <Here words={(person) => gridWords(person, rows.map((item) => item.id), Object.fromEntries(columns.map((column) => [column.id, column.title])))} />
      {/* The grid scrolls inside its own frame, so the head and the first column stay in view while the rows move. */}
      <div className="relative min-h-0 flex-1 overflow-auto rounded-lg border border-border">
        <table role="grid" aria-rowcount={total + 1} aria-colcount={cols} className="w-max min-w-full border-collapse text-left" onKeyDown={onKeyDown} onCopy={onCopy} onPaste={(event) => void onPaste(event)}>
          <thead>
            <tr role="row" aria-rowindex={1}>
              <th role="columnheader" className="sticky top-0 left-0 z-20 bg-surface px-2 py-2 font-medium">
                <span className="sr-only">Select rows</span>
              </th>
              {columns.map((column) => (
                <th
                  key={column.id}
                  role="columnheader"
                  className="sticky top-0 z-10 bg-surface px-2 py-2 font-medium"
                  style={{ width: widthOf(view, column.id), minWidth: widthOf(view, column.id), maxWidth: widthOf(view, column.id) }}
                  aria-sort={sortOf(column) === undefined ? undefined : sortOf(column) === "desc" ? "descending" : "ascending"}
                >
                  {member ? (
                    <>
                      <ColumnMenu book={book} table={table} view={view} column={column} order={ordered} act={act} files={config.files} />
                      <Resizer column={column} width={widthOf(view, column.id)} onResize={(width) => resize(column, width)} />
                    </>
                  ) : (
                    <span className="px-2">{column.title}</span>
                  )}
                  {/* The kind in small words, so that a column's values can be read without opening it. */}
                  <span className="block truncate px-2 text-xs font-normal text-muted">{KIND_NAMES[column.kind]}</span>
                </th>
              ))}
            </tr>
          </thead>
          <tbody ref={body}>
            <tr aria-hidden="true" style={{ height: first * height }}>
              <td colSpan={cols} />
            </tr>
            {visible.map((row, offset) => {
              const index = first + offset;
              return (
                <tr key={row.id} role="row" aria-rowindex={index + 2} aria-selected={picked.has(row.id)} style={{ height }} className="border-t border-border">
                  <td role="gridcell" className="sticky left-0 z-[1] bg-background px-2">
                    <span className="flex items-center gap-1 whitespace-nowrap">
                      {row.sample && <span className="text-xs text-muted">Sample</span>}
                      {member && (
                        <span className="flex items-center gap-1">
                          <input type="checkbox" aria-label={`Select row ${index + 1}`} className="size-5 accent-accent" checked={picked.has(row.id)} onChange={(event) => {
                            const next = new Set(picked);
                            if (event.target.checked) next.add(row.id);
                            else next.delete(row.id);
                            setPicked(next);
                          }} />
                          {/* The rare move is a native list laid over a more icon, so a row shows few controls. */}
                          <span className="icon-button relative has-focus-visible:outline-2 has-focus-visible:outline-offset-2 has-focus-visible:outline-accent">
                            <Icon name="ellipsis" />
                            <select aria-label={`Move row ${index + 1}`} className="absolute inset-0 size-full cursor-pointer opacity-0" value="" onChange={(event) => {
                              const target = event.target.value;
                              if (target === "top") void move(row.id, rows[0].id);
                              else if (target === "up") void move(row.id, rows[index - 1].id);
                              else if (target === "down") void move(row.id, rows[index + 2]?.id ?? null);
                              else void move(row.id, null);
                            }}>
                              <option value="">Move</option>
                              {index > 0 && <option value="top">To the top</option>}
                              {index > 0 && <option value="up">Up</option>}
                              {index < rows.length - 1 && <option value="down">Down</option>}
                              {index < rows.length - 1 && <option value="bottom">To the bottom</option>}
                            </select>
                          </span>
                        </span>
                      )}
                      {record && (
                        <Link href={record(row.id)} className="link px-2 text-sm" aria-label={`Record of row ${index + 1}`}>
                          Record
                        </Link>
                      )}
                      <button type="button" className="icon-button" aria-label={`Open row ${index + 1}`} title="Open" onClick={() => open(row.id)}>
                        <Icon name="expand" />
                      </button>
                    </span>
                  </td>
                  {columns.map((column, c) => {
                    const value = row.cells[column.id];
                    const text = cellText(column, value, ctx);
                    const isActive = index === current.row && c === current.column;
                    const inBlock = index >= area.top && index <= area.bottom && c >= area.left && c <= area.right;
                    const width = widthOf(view, column.id);
                    const editor = editorOf(people, row.id, column.id);
                    return (
                      <td
                        key={column.id}
                        ref={(element) => {
                          if (element) cells.current.set(`${row.id}/${column.id}`, element);
                          else cells.current.delete(`${row.id}/${column.id}`);
                        }}
                        role="gridcell"
                        tabIndex={isActive ? 0 : -1}
                        aria-label={`${column.title}: ${text || "Empty"}`}
                        aria-selected={inBlock}
                        aria-readonly={isWorkedOut(column.kind) || undefined}
                        className={`overflow-hidden px-2 align-middle ${inBlock ? "bg-border" : ""}`}
                        style={{ width, minWidth: width, maxWidth: width, height }}
                        onClick={() => go({ row: index, column: c })}
                        onDoubleClick={() => startEdit({ row: index, column: c })}
                      >
                        {editing && editing.cell.row === index && editing.cell.column === c ? (
                          <Editor
                            book={book}
                            rowId={row.id}
                            column={column}
                            value={value}
                            ctx={ctx}
                            act={act}
                            typed={editing.typed}
                            commit={commit}
                            cancel={cancel}
                            changed={reload}
                          />
                        ) : (
                          <span className="block truncate">{column.kind === "link" ? <LinkNames book={book} column={column} value={value} /> : text}</span>
                        )}
                        {editor && <span className="block truncate text-xs text-muted">{editor.name} is editing this</span>}
                        {isEmpty(value) && <span className="sr-only">Empty</span>}
                      </td>
                    );
                  })}
                </tr>
              );
            })}
            <tr aria-hidden="true" style={{ height: Math.max(0, rows.length - last) * height }}>
              <td colSpan={cols} />
            </tr>
          </tbody>
        </table>
      </div>
      {note && <p role="status">{note}</p>}
      <div className="flex flex-wrap items-center gap-x-4 gap-y-2">
        {member && (
          <button type="button" className="button-plain" onClick={() => void add(1)}>
            <Icon name="plus" />
            Add a row
          </button>
        )}
        <p className="text-sm text-muted">
          {total === 1 ? "1 row" : `${total} rows`}
          {hasMore ? ", and more below" : ""}.
        </p>
        {hasMore && (
          <button type="button" className="button-plain" onClick={more}>
            Show more rows
          </button>
        )}
        {member && selectedRows.length > 0 && (
          <Ask
            label={`Remove ${counted(selectedRows.length, "selected row", "selected rows")}`}
            name={`Remove ${counted(selectedRows.length, "selected row", "selected rows")}`}
            question={`Remove ${counted(selectedRows.length, "row", "rows")}? They cannot be brought back.`}
            yes="Remove the rows"
            no="Keep them"
            disabled={false}
            onYes={async () => {
              if (await remove(selectedRows.map((row) => row.id), `Removed ${counted(selectedRows.length, "row", "rows")}.`)) setPicked(new Set());
            }}
          />
        )}
      </div>
    </div>
  );
}

/** The edge of a header that sets the width: by dragging, or with the arrow keys. */
function Resizer({ column, width, onResize }: { column: TableColumn; width: number; onResize: (width: number) => void }) {
  const [drag, setDrag] = useState<{ x: number; width: number } | null>(null);
  const [live, setLive] = useState(width);
  const shown = drag ? live : width;
  return (
    <span
      role="separator"
      aria-orientation="vertical"
      aria-label={`Width of ${column.title}`}
      aria-valuenow={shown}
      aria-valuemin={WIDTH_LIMITS.min}
      aria-valuemax={WIDTH_LIMITS.max}
      tabIndex={0}
      className="absolute top-0 right-0 h-full w-2 cursor-col-resize"
      onKeyDown={(event) => {
        if (event.key === "ArrowLeft") onResize(width - 10);
        else if (event.key === "ArrowRight") onResize(width + 10);
      }}
      onPointerDown={(event) => {
        event.currentTarget.setPointerCapture(event.pointerId);
        setDrag({ x: event.clientX, width });
        setLive(width);
      }}
      onPointerMove={(event) => {
        if (drag) setLive(drag.width + event.clientX - drag.x);
      }}
      onPointerUp={() => {
        if (!drag) return;
        setDrag(null);
        onResize(live);
      }}
    />
  );
}
