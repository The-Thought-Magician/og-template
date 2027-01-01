"use client";

import { useCallback, useEffect, useState } from "react";
import { useSession } from "@/components/session";
import { api, type FormDesign, type TableCursor, type TablePage, type TableRow } from "@/lib/api";
import { answerColumns, answerWords, choiceNames } from "@/lib/form-results";

const PAGE = 20;

/** The answers one by one, as the table holds them, twenty at a time, with their cells in words. */
export function AnswersList({ tableId, design }: { tableId: string; design: FormDesign }) {
  const { fail } = useSession();
  const columns = answerColumns(design);
  const names = choiceNames(design);
  const [rows, setRows] = useState<TableRow[]>([]);
  const [loaded, setLoaded] = useState(false);
  const [next, setNext] = useState<TableCursor | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  const load = useCallback(
    (after?: TableCursor) =>
      api<TablePage>("POST", `/api/tables/${tableId}/query`, { limit: PAGE, zone: Intl.DateTimeFormat().resolvedOptions().timeZone, after }).then(
        (page) => {
          setRows((old) => (after ? [...old, ...page.rows] : page.rows));
          setNext(page.next);
          setLoaded(true);
          setError("");
        },
        (failure: unknown) => setError(fail(failure)),
      ),
    [tableId, fail],
  );

  useEffect(() => {
    void load();
  }, [load]);

  if (error) {
    return (
      <p role="alert" className="mt-2">
        {error}
      </p>
    );
  }
  if (!loaded) {
    return (
      <p role="status" className="mt-2">
        Loading
      </p>
    );
  }
  if (rows.length === 0) return <p className="mt-2">No answers yet.</p>;

  return (
    <div className="mt-2 grid gap-3">
      <div className="overflow-x-auto">
        <table className="w-full text-left">
          <caption className="sr-only">The answers, one by one</caption>
          <thead>
            <tr>
              {columns.map((column) => (
                <th key={column.column} scope="col" className="pr-4">
                  {column.label}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {rows.map((row) => (
              <tr key={row.id}>
                {columns.map((column) => (
                  <td key={column.column} className="break-words pr-4">
                    {answerWords(row.cells[column.column], names)}
                  </td>
                ))}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      {next && (
        <div>
          <button
            type="button"
            className="button-quiet"
            disabled={busy}
            onClick={() => {
              setBusy(true);
              void load(next).finally(() => setBusy(false));
            }}
          >
            Show more
          </button>
        </div>
      )}
    </div>
  );
}
