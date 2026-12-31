"use client";

import { useSearchParams } from "next/navigation";
import type { Book, BookTable, TableView } from "@/lib/api";
import type { Draft } from "@/lib/table-filter";
import { contextOf } from "@/lib/tables";
import { BoardView } from "./board-view";
import { CalendarView } from "./calendar-view";
import { ChartView } from "./chart-view";
import { GalleryView } from "./gallery-view";
import { RowDialog } from "./row-dialog";
import type { BookAct } from "./use-book";
import { useOpenRow } from "./use-open-row";

/** The views that are not a grid: a board, a calendar, a gallery or a chart. The row in the address opens over them. */
export function ViewBody({ book, table, view, act, version, draft, search }: { book: Book; table: BookTable; view: TableView; act: BookAct; version: number; draft: Draft; search: string }) {
  const params = useSearchParams();
  const openRow = useOpenRow();
  const ctx = contextOf(book, Intl.DateTimeFormat().resolvedOptions().timeZone);
  const rowId = params.get("row");

  return (
    <>
      {view.kind === "board" && <BoardView book={book} table={table} view={view} ctx={ctx} version={version} draft={draft} search={search} act={act} open={openRow} />}
      {view.kind === "calendar" && <CalendarView table={table} view={view} ctx={ctx} version={version} draft={draft} search={search} open={openRow} />}
      {view.kind === "gallery" && <GalleryView table={table} view={view} ctx={ctx} version={version} draft={draft} search={search} open={openRow} />}
      {view.kind === "chart" && <ChartView table={table} view={view} ctx={ctx} version={version} draft={draft} search={search} />}
      {rowId && <RowDialog key={rowId} book={book} table={table} ctx={ctx} rowId={rowId} ids={[]} version={version} act={act} onRow={openRow} />}
    </>
  );
}
