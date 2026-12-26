"use client";

import { useEffect, useRef, useState } from "react";
import { useSession } from "@/components/session";
import { api, type ApiError, type Archived, type Board } from "@/lib/api";
import { canChange } from "./card-parts";
import type { Act } from "./use-board";

const PAGE = 100;

/**
 * The archived lists and cards, newest first. Every page shown is read again on each change, so
 * that a row brought back does not shift the rows after it onto another page.
 */
export function Archive({ board, version, act, onOpen }: { board: Board; version: number; act: Act; onOpen: (cardId: string) => void }) {
  const { fail } = useSession();
  const [pages, setPages] = useState(1);
  const [rows, setRows] = useState<Archived[] | null>(null);
  const [error, setError] = useState("");
  const heading = useRef<HTMLHeadingElement>(null);

  useEffect(() => {
    let ignore = false;
    const reads = Array.from({ length: pages }, (_, index) => api<Archived[]>("GET", `/api/boards/${board.id}/archive?offset=${index * PAGE}`));
    Promise.all(reads).then(
      (answers) => {
        if (ignore) return;
        setRows(answers.flat());
        setError("");
      },
      (failure: ApiError) => {
        if (!ignore) setError(fail(failure));
      },
    );
    return () => {
      ignore = true;
    };
  }, [board.id, version, pages, fail]);

  async function bring(row: Archived) {
    const list = row.kind === "list";
    const worked = await act(() => api("POST", list ? `/api/lists/${row.id}` : `/api/cards/${row.id}`, { archived: false }), list ? "Brought back the list." : "Brought back the card.");
    // The row goes, so the focus goes to the heading that stays.
    if (worked) heading.current?.focus();
  }

  const editable = canChange(board);
  return (
    <section aria-label="Archive" className="flex flex-col gap-4">
      <h2 ref={heading} tabIndex={-1} className="text-lg font-medium">
        Archive
      </h2>
      {error && <p role="alert">{error}</p>}
      {!rows && !error && <p>Loading</p>}
      {rows &&
        (rows.length === 0 ? (
          <p>Nothing is archived.</p>
        ) : (
          <ul className="divide-y divide-border">
            {rows.map((row) => (
              <li key={`${row.kind}-${row.id}`} className="flex flex-col gap-2 py-3">
                <div className="flex flex-wrap items-center justify-between gap-3">
                  {row.kind === "list" ? (
                    <span>
                      <span className="text-sm text-muted">List</span> <span>{row.title}</span>
                    </span>
                  ) : (
                    <button type="button" className="link text-left" onClick={() => onOpen(row.id)}>
                      {row.title}
                    </button>
                  )}
                  {editable && (
                    <button type="button" className="button-quiet" aria-label={`Bring back ${row.title}`} onClick={() => bring(row)}>
                      Bring back
                    </button>
                  )}
                </div>
                {row.kind === "list" && <p className="text-sm text-muted">Its cards that were not archived come back with it.</p>}
                {row.kind === "card" && !board.lists.some((list) => list.id === row.list_id) && (
                  <p className="text-sm text-muted">Its list is archived. It shows on the board when the list is back.</p>
                )}
              </li>
            ))}
          </ul>
        ))}
      {rows && rows.length === pages * PAGE && (
        <button type="button" className="button-quiet self-start" onClick={() => setPages(pages + 1)}>
          More
        </button>
      )}
    </section>
  );
}
