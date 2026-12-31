"use client";

import { useState } from "react";
import type { BookTable, TableRow, TableView } from "@/lib/api";
import type { Draft, Group } from "@/lib/table-filter";
import { type Context, cellText } from "@/lib/tables";
import { addMonths, dayName, dayOf, monthEnd, monthName, monthStart, todayIn, weekdayName, weeksOf } from "@/lib/table-days";
import { useRows } from "./use-rows";

type Props = { table: BookTable; view: TableView; ctx: Context; version: number; open: (id: string, ids: string[]) => void; draft: Draft; search: string };
type Entry = { row: TableRow; role: "Starts" | "Ends" };

/** The rows of a month of a date column, and of its end column when the view has one. Only this month is read. */
function monthFilter(dateId: string, endId: string | null, first: string, last: string): Group {
  const within = (column: string): Group => ({ all: [{ column, op: "on_or_after", value: first }, { column, op: "on_or_before", value: last }] });
  return endId ? { any: [within(dateId), within(endId)] } : within(dateId);
}

/** One month of the rows by their date: each row shows on its start day and, when it has one, on its end day. */
export function CalendarView({ table, view, ctx, version, open, draft, search }: Props) {
  const zone = ctx.zone;
  const [first, setFirst] = useState(() => monthStart(todayIn(zone)));
  const dateId = String(view.options.date);
  const endId = view.options.end ? String(view.options.end) : null;
  const last = monthEnd(first);
  const rows = useRows(table.id, { filter: { all: [draft.filter, monthFilter(dateId, endId, first, last)] } }, search, version);
  const weeks = weeksOf(first);

  // The rows on each day, in the order the rows came.
  const days = new Map<string, Entry[]>();
  const put = (value: unknown, entry: Entry) => {
    if (typeof value !== "string") return;
    const day = dayOf(value, zone);
    days.set(day, [...(days.get(day) ?? []), entry]);
  };
  for (const row of rows.rows) {
    put(row.cells[dateId], { row, role: "Starts" });
    if (endId) put(row.cells[endId], { row, role: "Ends" });
  }
  const title = (row: TableRow) => cellText(table.columns[0], row.cells[table.columns[0].id], ctx) || "Untitled row";
  // The days of the month that have rows, with their rows, for the list on a phone.
  const listed = weeks.flat().flatMap((cell) => {
    const entries = cell.inMonth ? days.get(cell.day) : undefined;
    return entries ? [{ cell, entries }] : [];
  });

  return (
    <section aria-label="Calendar" className="flex flex-col gap-3">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h2 className="text-lg font-medium">{monthName(first)}</h2>
        <div className="flex gap-2">
          <button type="button" className="button-quiet" onClick={() => setFirst(addMonths(first, -1))}>
            Previous
          </button>
          <button type="button" className="button-quiet" onClick={() => setFirst(monthStart(todayIn(zone)))}>
            Today
          </button>
          <button type="button" className="button-quiet" onClick={() => setFirst(addMonths(first, 1))}>
            Next
          </button>
        </div>
      </div>
      {rows.error && <p role="alert">{rows.error}</p>}
      {rows.loading && <p role="status">Loading</p>}

      <div className="hidden overflow-x-auto sm:block">
        <table aria-label={monthName(first)} className="w-full table-fixed border-collapse text-sm">
          <thead>
            <tr>
              {weeks[0].map((cell) => (
                <th key={cell.day} scope="col" className="border border-border p-1 text-left font-medium">
                  {weekdayName(cell.day)}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {weeks.map((week) => (
              <tr key={week[0].day}>
                {week.map((cell) => (
                  <td key={cell.day} className={`h-28 border border-border p-1 align-top ${cell.inMonth ? "" : "bg-border/40"}`}>
                    {cell.inMonth && (
                      <>
                        <time dateTime={cell.day} className="font-medium">
                          {Number(cell.day.slice(8))}
                        </time>
                        <ul>
                          {(days.get(cell.day) ?? []).map((entry) => (
                            <li key={`${entry.row.id}-${entry.role}`} className="mt-1">
                              <button type="button" className="break-words text-left font-medium" onClick={() => open(entry.row.id, rows.rows.map((item) => item.id))}>
                                {title(entry.row)}
                              </button>
                              <span className="block text-xs text-muted">{entry.role}</span>
                            </li>
                          ))}
                        </ul>
                      </>
                    )}
                  </td>
                ))}
              </tr>
            ))}
          </tbody>
        </table>
      </div>

      <div className="sm:hidden">
        {listed.length === 0 ? (
          <p className="text-muted">No rows this month.</p>
        ) : (
          <ol aria-label="Days with rows" className="flex flex-col gap-3">
            {listed.map(({ cell, entries }) => (
              <li key={cell.day}>
                <h3 className="font-medium">{dayName(cell.day)}</h3>
                <ul>
                  {entries.map((entry) => (
                    <li key={`${entry.row.id}-${entry.role}`} className="mt-1">
                      <button type="button" className="break-words text-left font-medium" onClick={() => open(entry.row.id, rows.rows.map((item) => item.id))}>
                        {title(entry.row)}
                      </button>
                      <span className="block text-xs text-muted">{entry.role}</span>
                    </li>
                  ))}
                </ul>
              </li>
            ))}
          </ol>
        )}
      </div>

      {rows.hasMore && (
        <div className="flex flex-col items-start gap-2">
          <p>Some rows of this month are not shown yet.</p>
          <button type="button" className="button-quiet" onClick={() => rows.more()}>
            More
          </button>
        </div>
      )}
    </section>
  );
}
