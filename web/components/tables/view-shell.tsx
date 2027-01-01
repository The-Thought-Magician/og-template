"use client";

import { useState } from "react";
import { useSearchParams } from "next/navigation";
import { api, type Book, type BookTable, type TableView } from "@/lib/api";
import { type Draft, draftFromAddress, draftOf } from "@/lib/table-filter";
import { contextOf } from "@/lib/tables";
import { ExportCsv } from "./csv-export";
import { FilterBar } from "./filter-bar";
import { TableBody } from "./table-body";
import type { BookAct } from "./use-book";
import { ViewBody } from "./view-body";
import { ViewMenu } from "./view-menu";

/**
 * The open view, whatever its kind: the toolbar, the rows and the export. The filter and sort the person works on, and
 * the search, are kept here, so every kind of view reads them. They stay until the view is saved; the search is never saved.
 */
export function ViewShell({ book, table, view, act, version, record }: { book: Book; table: BookTable; view: TableView; act: BookAct; version: number; record?: (id: string) => string }) {
  const member = book.role !== "viewer";
  const params = useSearchParams();
  // An answer's link opens the table with its filter and sort, not saved.
  const [draft, setDraft] = useState<Draft>(() => draftFromAddress(params.get("draft")) ?? draftOf(view));
  const [search, setSearch] = useState("");
  const ctx = contextOf(book, Intl.DateTimeFormat().resolvedOptions().timeZone);

  // The view keeps its other options; saving replaces the filter and the sort only.
  async function save(next: Draft) {
    await act(() => api("POST", `/api/views/${view.id}`, { options: { ...view.options, filter: next.filter, sort: next.sort } }), "Saved the view.");
  }

  return (
    <div className="flex flex-col gap-4">
      <FilterBar
        book={book}
        table={table}
        view={view}
        ctx={ctx}
        member={member}
        draft={draft}
        onDraft={setDraft}
        search={search}
        onSearch={setSearch}
        onSave={save}
        tools={<ViewMenu book={book} table={table} view={view} act={act} />}
      />
      {view.kind === "grid" ? (
        <TableBody book={book} table={table} view={view} act={act} version={version} draft={draft} search={search} record={record} />
      ) : (
        <ViewBody book={book} table={table} view={view} act={act} version={version} draft={draft} search={search} />
      )}
      <ExportCsv table={table} view={view} draft={draft} search={search} />
    </div>
  );
}
