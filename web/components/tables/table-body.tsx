"use client";

import { useMemo } from "react";
import { useSearchParams } from "next/navigation";
import { useSession } from "@/components/session";
import { type Book, type BookTable, type TableView } from "@/lib/api";
import type { Draft } from "@/lib/table-filter";
import { clashesOf } from "@/lib/table-clash";
import { cellText, contextOf } from "@/lib/tables";
import { GroupSections } from "./group-sections";
import { Grid } from "./grid";
import { RowDialog } from "./row-dialog";
import type { BookAct } from "./use-book";
import { useOpenRow } from "./use-open-row";
import { useRows } from "./use-rows";

/** The grid of the open view: its rows, read a page at a time with the filter, sort and search that the page shows. */
export function TableBody({ book, table, view, act, version, draft, search, record }: { book: Book; table: BookTable; view: TableView; act: BookAct; version: number; draft: Draft; search: string; record?: (id: string) => string }) {
  const { config } = useSession();
  const params = useSearchParams();
  const rows = useRows(table.id, { filter: draft.filter, sort: draft.sort }, search, version);
  const ctx = contextOf(book, Intl.DateTimeFormat().resolvedOptions().timeZone);
  const rowId = params.get("row");
  const clashes = useMemo(() => clashesOf(rows.rows, rows.ours, table.columns), [rows.rows, rows.ours, table.columns]);
  // The row in the address is open over the grid; Back closes it.
  const openRow = useOpenRow();

  return (
    <>
      {rows.error && <p role="alert">{rows.error}</p>}
      {rows.news && <p role="status">{rows.news}</p>}
      {clashes.map((clash) => (
          <div key={`${clash.row}/${clash.column.id}`} role="alert" className="flex flex-wrap items-center gap-3 rounded-lg border border-border p-3">
            <p>
              {clash.column.title} was saved again by someone else. Your value: {cellText(clash.column, clash.mine, ctx) || "Empty"}. Saved now: {cellText(clash.column, clash.theirs, ctx) || "Empty"}.
            </p>
            <button type="button" className="button" onClick={() => void rows.keepMine(clash)}>
              Keep mine
            </button>
            <button type="button" className="button-quiet" onClick={() => rows.useSaved(clash)}>
              Use the saved one
            </button>
          </div>
      ))}
      {rows.loading && rows.rows.length === 0 && <p role="status">Loading</p>}
      {!config.files && table.columns.some((column) => column.kind === "file") && <p className="text-sm text-muted">Files are turned off, so file cells cannot be changed.</p>}
      {view.options.group ? (
        <GroupSections book={book} table={table} view={view} ctx={ctx} filter={draft.filter} sort={draft.sort} search={search} version={version} act={act} open={openRow} />
      ) : (
        <Grid
          book={book}
          table={table}
          view={view}
          ctx={ctx}
          rows={rows.rows}
          total={rows.total}
          hasMore={rows.hasMore}
          act={act}
          edit={rows.edit}
          remove={rows.remove}
          add={rows.add}
          move={rows.move}
          reload={rows.reload}
          more={rows.more}
          open={openRow}
          record={record}
        />
      )}
      {rowId && <RowDialog key={rowId} book={book} table={table} ctx={ctx} rowId={rowId} ids={rows.rows.map((row) => row.id)} version={version} act={act} onRow={openRow} />}
    </>
  );
}
