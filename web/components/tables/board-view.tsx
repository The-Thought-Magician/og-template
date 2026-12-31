"use client";

import { type PointerEvent as ReactPointerEvent, type RefObject, useEffect, useId, useRef, useState } from "react";
import type { Spot } from "@/components/boards/drop";
import { type Drag, useDrag } from "@/components/boards/use-drag";
import { api, type Book, type BookTable, type TableColumn, type TableRow, type TableView } from "@/lib/api";
import { type Condition, type Draft } from "@/lib/table-filter";
import { type Context, cellText, shownColumns } from "@/lib/tables";
import type { BookAct } from "./use-book";
import { useRows } from "./use-rows";

/** A column of the board: a choice, or the rows with no choice. Its rows are the ones that hold the choice. */
type Lane = { id: string; name: string; cond: Condition };
/** The rows each lane has loaded, by lane id, so that a drop, a move form and the drag's title know the order. */
type Reading = RefObject<Map<string, TableRow[]>>;
/** Starts a drag of a card. The title is kept for the panel that follows the pointer. */
type Start = (event: ReactPointerEvent<HTMLElement>, cardId: string, title: string) => void;
type Props = { book: Book; table: BookTable; view: TableView; ctx: Context; version: number; act: BookAct; open: (id: string, ids: string[]) => void; draft: Draft; search: string };

/** The title of a row: its name column as the grid reads it. */
const titleOf = (table: BookTable, row: TableRow, ctx: Context) => cellText(table.columns[0], row.cells[table.columns[0].id], ctx) || "Untitled row";

/**
 * The rows of a table as one column per choice of a choice column, and one for rows with no choice.
 * A card is dragged to another column or moved with its Move form. Each column reads its own rows.
 */
export function BoardView({ book, table, view, ctx, version, act, open, draft, search }: Props) {
  const member = book.role !== "viewer";
  const by = table.columns.find((column) => column.id === String(view.options.by))!;
  const choices = (by.options.choices as { id: string; name: string }[] | undefined) ?? [];
  const lanes: Lane[] = [
    { id: "", name: "No choice", cond: { column: by.id, op: "empty" } },
    ...choices.map((choice) => ({ id: choice.id, name: choice.name, cond: { column: by.id, op: "any_of", value: [choice.id] } })),
  ];
  const area = useRef<HTMLDivElement>(null);
  const reading: Reading = useRef(new Map<string, TableRow[]>());

  // Where a row sits now: its lane, and the id of the row after it in that lane, or null.
  function placeOf(id: string) {
    for (const [listId, rows] of reading.current) {
      const at = rows.findIndex((row) => row.id === id);
      if (at >= 0) return { listId, after: rows[at + 1]?.id ?? null };
    }
    return null;
  }

  // A row moved to the place it already has sends nothing. A new choice is written first, then the place in the table.
  async function moveRow(id: string, spot: Spot) {
    const place = placeOf(id);
    if (!place || (place.listId === spot.listId && place.after === spot.before)) return;
    await act(async () => {
      if (place.listId !== spot.listId) await api("POST", `/api/tables/${table.id}/rows/change`, { rows: [{ id, cells: { [by.id]: spot.listId || null } }] });
      await api("POST", `/api/rows/${id}/move`, { before: spot.before });
    }, "Moved the row.");
  }

  const { drag, start: startDrag, ghost } = useDrag(area, member, (cardId, spot) => void moveRow(cardId, spot));
  const [dragTitle, setDragTitle] = useState("");
  const start: Start = (event, cardId, title) => {
    setDragTitle(title);
    startDrag(event, cardId);
  };

  return (
    <section aria-label="Board" className="flex flex-col gap-3">
      {member && <p className="text-sm text-muted">{`Cards are grouped by ${by.title}. Drag a card, or use its Move control, to change its ${by.title}.`}</p>}
      <div ref={ghost} aria-hidden="true" hidden={!drag} className="pointer-events-none fixed top-0 left-0 z-50 max-w-48 rounded-md border border-border bg-background px-3 py-2 text-sm shadow-lg">
        {dragTitle}
      </div>
      <div ref={area} role="region" aria-label="Lanes" tabIndex={-1} className="flex items-start gap-4 overflow-x-auto pb-2">
        {lanes.map((lane) => (
          <LaneColumn
            key={lane.id || "none"}
            draft={draft}
            search={search}
            lane={lane}
            lanes={lanes}
            table={table}
            view={view}
            ctx={ctx}
            version={version}
            drag={drag}
            member={member}
            reading={reading}
            start={start}
            onMove={moveRow}
            open={open}
            by={by}
          />
        ))}
      </div>
    </section>
  );
}

type LaneProps = {
  lane: Lane;
  lanes: Lane[];
  table: BookTable;
  view: TableView;
  ctx: Context;
  version: number;
  drag: Drag | null;
  member: boolean;
  reading: Reading;
  start: Start;
  onMove: (id: string, spot: Spot) => Promise<void>;
  open: (id: string, ids: string[]) => void;
  by: TableColumn;
  draft: Draft;
  search: string;
};

/** One column of the board. Its rows are read with the filter and sort on the page, and its own choice. */
function LaneColumn({ lane, lanes, table, view, ctx, version, drag, member, reading, start, onMove, open, by, draft, search }: LaneProps) {
  const titleId = useId();
  const rows = useRows(table.id, { filter: { all: [draft.filter, lane.cond] }, sort: draft.sort }, search, version);
  useEffect(() => {
    reading.current.set(lane.id, rows.rows);
  }, [reading, lane.id, rows.rows]);
  const target = drag?.spot?.listId === lane.id;
  const shown = shownColumns(table, view).filter((column) => column.id !== table.columns[0].id && column.id !== by.id);

  return (
    <section data-list-id={lane.id} aria-labelledby={titleId} className={`flex w-64 shrink-0 flex-col gap-3 rounded-xl border p-3 ${target ? "border-accent" : "border-border"}`}>
      <h3 id={titleId} className="flex items-baseline justify-between gap-2 text-base font-medium">
        <span>{lane.name}</span>
        <span className="text-sm text-muted">{`${rows.total} ${rows.total === 1 ? "card" : "cards"}`}</span>
      </h3>
      {rows.error && <p role="alert">{rows.error}</p>}
      {rows.loading && <p role="status">Loading</p>}
      <ul className="flex flex-col gap-2">
        {rows.rows.map((row) => (
          <Card
            key={row.id}
            row={row}
            table={table}
            ctx={ctx}
            shown={shown}
            lanes={lanes}
            listId={lane.id}
            member={member}
            dragging={drag?.cardId === row.id}
            reading={reading}
            start={start}
            onMove={onMove}
            open={open}
          />
        ))}
      </ul>
      {rows.hasMore && (
        <button type="button" className="button-quiet" onClick={() => rows.more()}>
          More
        </button>
      )}
    </section>
  );
}

type CardProps = {
  row: TableRow;
  table: BookTable;
  ctx: Context;
  shown: TableColumn[];
  lanes: Lane[];
  listId: string;
  member: boolean;
  dragging: boolean;
  reading: Reading;
  start: Start;
  onMove: (id: string, spot: Spot) => Promise<void>;
  open: (id: string, ids: string[]) => void;
};

/** A card: its title opens the row, and its shown cells follow. A press on the card starts a drag; Move opens the form. */
function Card({ row, table, ctx, shown, lanes, listId, member, dragging, reading, start, onMove, open }: CardProps) {
  const [moving, setMoving] = useState(false);
  const formId = useId();
  const title = titleOf(table, row, ctx);

  return (
    <li data-card-id={row.id} onPointerDown={(event) => start(event, row.id, title)} className={`select-none rounded-md border border-border bg-background p-3 ${dragging ? "opacity-50" : ""}`}>
      <button type="button" className="break-words text-left font-medium" onClick={() => open(row.id, lanes.flatMap((item) => reading.current.get(item.id)?.map((other) => other.id) ?? []))}>
        {title}
      </button>
      <dl className="mt-2 flex flex-col gap-1 text-sm">
        {shown.map((column) => (
          <div key={column.id} className="flex flex-wrap gap-x-2">
            <dt className="text-muted">{column.title}</dt>
            <dd className="break-words">{cellText(column, row.cells[column.id], ctx) || "Empty"}</dd>
          </div>
        ))}
      </dl>
      {member && (
        <div data-no-drag>
          <button type="button" aria-label={`Move ${title}`} aria-expanded={moving} aria-controls={formId} className="button-quiet mt-2 min-h-8 px-2 py-1 text-sm" onClick={() => setMoving(!moving)}>
            Move
          </button>
          <div id={formId}>
            {moving && (
              <MoveForm
                row={row}
                table={table}
                ctx={ctx}
                lanes={lanes}
                listId={listId}
                reading={reading}
                onMove={(lane, before) => {
                  setMoving(false);
                  return onMove(row.id, { listId: lane, before });
                }}
              />
            )}
          </div>
        </div>
      )}
    </li>
  );
}

/** The keyboard way to move a card: a column, then a place in it. "At the end" puts it after the last card of the column. */
function MoveForm({ row, table, ctx, lanes, listId, reading, onMove }: { row: TableRow; table: BookTable; ctx: Context; lanes: Lane[]; listId: string; reading: Reading; onMove: (listId: string, before: string | null) => Promise<void> }) {
  const [lane, setLane] = useState(listId);
  const [before, setBefore] = useState("");
  const places = (reading.current.get(lane) ?? []).filter((item) => item.id !== row.id);

  return (
    <form
      className="mt-2 flex flex-col gap-2 text-sm"
      onSubmit={(event) => {
        event.preventDefault();
        void onMove(lane, before || null);
      }}
    >
      <label className="flex flex-col gap-1">
        Column
        <select
          className="input"
          value={lane}
          onChange={(event) => {
            setLane(event.target.value);
            setBefore("");
          }}
        >
          {lanes.map((item) => (
            <option key={item.id || "none"} value={item.id}>
              {item.name}
            </option>
          ))}
        </select>
      </label>
      <label className="flex flex-col gap-1">
        Position
        <select className="input" value={before} onChange={(event) => setBefore(event.target.value)}>
          <option value="">At the end</option>
          {places.map((item) => (
            <option key={item.id} value={item.id}>
              {`Before ${titleOf(table, item, ctx)}`}
            </option>
          ))}
        </select>
      </label>
      <button type="submit" className="button">
        Move
      </button>
    </form>
  );
}
