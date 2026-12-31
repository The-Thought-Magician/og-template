"use client";

import { useSearchParams } from "next/navigation";
import { useSession } from "@/components/session";
import { type Book, type BookTable, type TableView } from "@/lib/api";
import type { Draft } from "@/lib/table-filter";
import { contextOf } from "@/lib/tables";
import { GroupSections } from "./group-sections";
import { Grid } from "./grid";
import { RowDialog } from "./row-dialog";
import type { BookAct } from "./use-book";
import { useOpenRow } from "./use-open-row";
import { useRows } from "./use-rows";

/** The grid of the open view: its rows, read a page at a time with the filter, sort and search that the page shows. */
export function TableBody({ book, table, view, act, version, draft, search }: { book: Book; table: BookTable; view: TableView; act: BookAct; version: number; draft: Draft; search: string }) {
  const { config } = useSession();
  const params = useSearchParams();
  const rows = useRows(table.id, { filter: draft.filter, sort: draft.sort }, search, version);
  const ctx = contextOf(book, Intl.DateTimeFormat().resolvedOptions().timeZone);
  const rowId = params.get("row");
  // The row in the address is open over the grid; Back closes it.
  const openRow = useOpenRow();

  return (
    <>
      {rows.error && <p role="alert">{rows.error}</p>}
      {rows.news && <p role="status">{rows.news}</p>}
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
        />
      )}
      {rowId && <RowDialog key={rowId} book={book} table={table} ctx={ctx} rowId={rowId} ids={rows.rows.map((row) => row.id)} version={version} act={act} onRow={openRow} />}
    </>
  );
}
