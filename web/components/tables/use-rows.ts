"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useSession } from "@/components/session";
import { api, type ApiError, type TableCursor, type TablePage, type TableRow } from "@/lib/api";
import { type Clash, forget, type Ours } from "@/lib/table-clash";

/** Rows per page, as the query route allows at most 200. */
export const PAGE = 200;

type Shown = { key: string; rows: TableRow[]; total: number; next: TableCursor | null };
type Edit = { id: string; cells: Record<string, unknown> };

/** What this person saved, kept for the cells they changed, so that a later save by someone else can be seen. */
function kept(prev: Ours, edits: Edit[], saved: TableRow[]): Ours {
  const next = new Map(prev);
  for (const item of edits) {
    const row = saved.find((found) => found.id === item.id);
    if (!row) continue;
    const cells: Record<string, unknown> = {};
    for (const column of Object.keys(item.cells)) cells[column] = row.cells[column] ?? null;
    next.set(item.id, { ...prev.get(item.id), ...cells });
  }
  return next;
}

/**
 * The rows of a table that a view asks for, a page at a time. `options` holds the view's filter and sort;
 * `refresh` changes when the rows must be read again, such as after a live change to the book.
 */
export function useRows(tableId: string, options: Record<string, unknown>, search: string, refresh: number) {
  const { fail } = useSession();
  const [shown, setShown] = useState<Shown>({ key: "", rows: [], total: 0, next: null });
  const [error, setError] = useState("");
  const [news, setNews] = useState("");
  const [ours, setOurs] = useState<Ours>(() => new Map());
  // Only the newest request is kept, so an older answer never replaces a newer one.
  const latest = useRef(0);
  const query = JSON.stringify({ filter: options.filter, sort: options.sort, search: search || undefined });

  // A request whose answer is not the newest is dropped, so an older answer never replaces a newer one.
  const send = useCallback(
    (sent: string, after: TableCursor | null) => {
      const ticket = ++latest.current;
      const zone = Intl.DateTimeFormat().resolvedOptions().timeZone;
      return api<TablePage>("POST", `/api/tables/${tableId}/query`, { ...JSON.parse(sent), limit: PAGE, zone, after: after ?? undefined }).then(
        (page) => {
          if (ticket !== latest.current) return;
          setShown((prev) => ({ key: sent, rows: after && prev.key === sent ? [...prev.rows, ...page.rows] : page.rows, total: page.total, next: page.next }));
          setError("");
        },
        (failure: ApiError) => {
          if (ticket === latest.current) setError(fail(failure));
        },
      );
    },
    [tableId, fail],
  );

  useEffect(() => {
    void send(query, null);
  }, [send, query, refresh]);

  const reload = () => send(query, null);
  const current = shown.key === query;

  // An edit shows at once, unless `shows` is false: a link cell is only read from the server. When the server
  // refuses the edit, the cells go back and the sentence says why.
  async function edit(edits: Edit[], done = "", shows = true) {
    const originals = new Map(shown.rows.filter((row) => edits.some((item) => item.id === row.id)).map((row) => [row.id, row] as const));
    if (shows)
      setShown((prev) => ({
        ...prev,
        rows: prev.rows.map((row) => {
          const item = edits.find((found) => found.id === row.id);
          return item ? { ...row, cells: { ...row.cells, ...item.cells } } : row;
        }),
      }));
    setNews("");
    setError("");
    try {
      const saved = await api<TableRow[]>("POST", `/api/tables/${tableId}/rows/change`, { rows: edits });
      // A read that started before this save is dropped, so that it cannot show the old value again.
      latest.current++;
      setOurs((prev) => kept(prev, edits, saved));
      setShown((prev) => ({ ...prev, rows: prev.rows.map((row) => saved.find((item) => item.id === row.id) ?? row) }));
      setNews(done);
      return true;
    } catch (failure) {
      setShown((prev) => ({ ...prev, rows: prev.rows.map((row) => originals.get(row.id) ?? row) }));
      setError(fail(failure));
      return false;
    }
  }

  async function remove(ids: string[], done = "") {
    setNews("");
    setError("");
    try {
      await api("POST", `/api/tables/${tableId}/rows/delete`, { ids });
      setShown((prev) => ({ ...prev, rows: prev.rows.filter((row) => !ids.includes(row.id)), total: prev.total - ids.length }));
      setNews(done);
      return true;
    } catch (failure) {
      setError(fail(failure));
      return false;
    }
  }

  // New rows go at the end of the table, and the page is read again so that the view places them.
  async function add(count: number) {
    setNews("");
    setError("");
    try {
      await api("POST", `/api/tables/${tableId}/rows`, { rows: Array.from({ length: count }, () => ({ cells: {} })) });
      await reload();
      return true;
    } catch (failure) {
      setError(fail(failure));
      return false;
    }
  }

  async function move(id: string, before: string | null) {
    setNews("");
    setError("");
    try {
      await api("POST", `/api/rows/${id}/move`, { before });
      await reload();
      return true;
    } catch (failure) {
      setError(fail(failure));
      return false;
    }
  }

  const rows = useMemo(() => (current ? shown.rows : []), [current, shown.rows]);

  // A later save by someone else stands until the person picks: "keep mine" saves theirs again, the other forgets theirs.
  function keepMine(clash: Clash) {
    return edit([{ id: clash.row, cells: { [clash.column.id]: clash.mine } }]);
  }

  function useSaved(clash: Clash) {
    setOurs((prev) => forget(prev, clash));
  }

  return {
    rows,
    ours,
    keepMine,
    useSaved,
    total: current ? shown.total : 0,
    hasMore: current && shown.next !== null,
    loading: !current && error === "",
    error,
    news,
    more: () => shown.next && send(query, shown.next),
    edit,
    remove,
    add,
    move,
    reload,
  };
}
