"use client";

import { useState } from "react";
import { useSession } from "@/components/session";
import { type Book, type BookTable, type TableView } from "@/lib/api";
import { contextOf } from "@/lib/tables";
import { Grid } from "./grid";
import type { BookAct } from "./use-book";
import { useRows } from "./use-rows";

/** The open table: its rows, read a page at a time for the view, with a search of its own. */
export function TableBody({ book, table, view, act, version }: { book: Book; table: BookTable; view: TableView; act: BookAct; version: number }) {
  const { config } = useSession();
  const [search, setSearch] = useState("");
  const rows = useRows(table.id, view.options, search, version);
  const ctx = contextOf(book, Intl.DateTimeFormat().resolvedOptions().timeZone);
  return (
    <div className="flex flex-col gap-4">
      <label className="flex max-w-sm flex-col gap-1">
        Search this table
        <input type="search" className="input" value={search} onChange={(event) => setSearch(event.target.value)} />
      </label>
      {rows.error && <p role="alert">{rows.error}</p>}
      {rows.news && <p role="status">{rows.news}</p>}
      {rows.loading && rows.rows.length === 0 && <p role="status">Loading</p>}
      {!config.files && table.columns.some((column) => column.kind === "file") && <p className="text-sm text-muted">Files are turned off, so file cells cannot be changed.</p>}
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
      />
    </div>
  );
}
