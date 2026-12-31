"use client";

import { useEffect, useState } from "react";
import { api, type BookTable, type TableRow, type TableView } from "@/lib/api";
import { type Context, cellText, shownColumns } from "@/lib/tables";
import type { Draft } from "@/lib/table-filter";
import { useRows } from "./use-rows";

type StoredFile = { id: string; name: string };
const IMAGE = /\.(avif|gif|jpe?g|png|svg|webp)$/i;

type Props = { table: BookTable; view: TableView; ctx: Context; version: number; open: (id: string, ids: string[]) => void; draft: Draft; search: string };

/** The rows as cards: each with the first image of its cover column, and the cells shown in the view. */
export function GalleryView({ table, view, ctx, version, open, draft, search }: Props) {
  const coverId = String(view.options.cover);
  const rows = useRows(table.id, { filter: draft.filter, sort: draft.sort }, search, version);
  const shown = shownColumns(table, view).filter((column) => column.id !== table.columns[0].id && column.id !== coverId);
  const title = (row: TableRow) => cellText(table.columns[0], row.cells[table.columns[0].id], ctx) || "Untitled row";

  return (
    <section aria-label="Gallery" className="flex flex-col gap-3">
      {rows.error && <p role="alert">{rows.error}</p>}
      {rows.loading && <p role="status">Loading</p>}
      {!rows.loading && !rows.error && rows.rows.length === 0 && <p className="text-muted">No rows to show.</p>}
      <ul className="grid gap-4 sm:grid-cols-2 lg:grid-cols-3">
        {rows.rows.map((row) => {
          const picture = ((row.cells[coverId] as StoredFile[] | null) ?? []).find((file) => IMAGE.test(file.name));
          return (
            <li key={row.id} className="flex flex-col gap-3 rounded-xl border border-border bg-surface p-3">
              {picture && <Cover rowId={row.id} columnId={coverId} file={picture} />}
              <button type="button" className="break-words text-left font-medium" onClick={() => open(row.id, rows.rows.map((item) => item.id))}>
                {title(row)}
              </button>
              <dl className="flex flex-col gap-1 text-sm">
                {shown.map((column) => (
                  <div key={column.id} className="flex flex-wrap gap-x-2">
                    <dt className="text-muted">{column.title}</dt>
                    <dd className="break-words">{cellText(column, row.cells[column.id], ctx) || "Empty"}</dd>
                  </div>
                ))}
              </dl>
            </li>
          );
        })}
      </ul>
      {rows.hasMore && (
        <button type="button" className="button-quiet self-start" onClick={() => rows.more()}>
          More
        </button>
      )}
    </section>
  );
}

/** The picture of a file, with its name as the text. Until the picture is read, or when it cannot be, the name shows. */
function Cover({ rowId, columnId, file }: { rowId: string; columnId: string; file: StoredFile }) {
  const [url, setUrl] = useState<string | null>(null);

  useEffect(() => {
    let live = true;
    api<{ url: string }>("GET", `/api/rows/${rowId}/files/${columnId}/${file.id}/download`).then(
      (answer) => {
        if (live) setUrl(answer.url);
      },
      () => {},
    );
    return () => {
      live = false;
    };
  }, [rowId, columnId, file.id]);

  return url ? <img src={url} alt={file.name} className="h-40 w-full rounded-md object-cover" /> : <p className="break-words text-sm text-muted">{file.name}</p>;
}
