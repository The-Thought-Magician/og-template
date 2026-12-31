"use client";

import { useState } from "react";
import { useSession } from "@/components/session";
import { type BookTable, request, type TableExport, type TableView } from "@/lib/api";
import type { Draft } from "@/lib/table-filter";

/** The name of the file: the table's title with each character a file name should not hold written as `_`, as the server does. */
export function fileNameOf(title: string) {
  return `${title.replace(/[^\p{L}\p{N} \-_.]/gu, "_")}.csv`;
}

/**
 * Downloads the rows as they are shown: the view's columns, order and hidden columns, with the filter, sort and search
 * on the page. Viewers may export too.
 */
export function ExportCsv({ table, view, draft, search }: { table: BookTable; view: TableView; draft: Draft; search: string }) {
  const { fail } = useSession();
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState("");

  async function download() {
    setBusy(true);
    setProblem("");
    try {
      const body: TableExport = {
        view: view.id,
        filter: draft.filter,
        search: search || null,
        sort: draft.sort,
        hidden: (view.options.hidden as string[] | undefined) ?? [],
        zone: Intl.DateTimeFormat().resolvedOptions().timeZone,
      };
      const blob = await (await request("POST", `/api/tables/${table.id}/export`, body)).blob();
      const url = URL.createObjectURL(blob);
      const link = document.createElement("a");
      link.href = url;
      link.download = fileNameOf(table.title);
      link.click();
      URL.revokeObjectURL(url);
    } catch (failure) {
      setProblem(fail(failure));
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="flex flex-wrap items-center gap-3">
      <button type="button" className="button-quiet" disabled={busy} onClick={download}>
        Export as CSV
      </button>
      {busy && <p role="status">Exporting</p>}
      {problem && <p role="alert">{problem}</p>}
    </div>
  );
}
