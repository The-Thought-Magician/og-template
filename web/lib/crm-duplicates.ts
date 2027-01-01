import { isWorkedOut } from "./tables";
import type { BookTable, TableColumn, TableRow } from "./api";

/** The columns a joined pair is compared on: every column that is not worked out by the app. */
export const comparedColumns = (table: BookTable): TableColumn[] => table.columns.filter((column) => !isWorkedOut(column.kind));

/** A link or a file is never chosen: both rows keep theirs. Any other column is chosen when the two differ. */
export const choosable = (column: TableColumn) => column.kind !== "link" && column.kind !== "file";

/** Two values that are the same once they are written as JSON. */
export const sameValue = (left: unknown, right: unknown) => JSON.stringify(left ?? null) === JSON.stringify(right ?? null);

/**
 * Which row's value each choosable column takes at first: the kept row's, unless it is empty and the other row's is not.
 * A column that is the same in both needs no choice.
 */
export function startPicks(table: BookTable, keep: TableRow, drop: TableRow, isEmptyValue: (value: unknown) => boolean): Record<string, string> {
  const picks: Record<string, string> = {};
  for (const column of comparedColumns(table)) {
    if (!choosable(column) || sameValue(keep.cells[column.id], drop.cells[column.id])) continue;
    picks[column.id] = isEmptyValue(keep.cells[column.id]) && !isEmptyValue(drop.cells[column.id]) ? drop.id : keep.id;
  }
  return picks;
}

/** What the API is told about each chosen column: `keep` when the kept row's value is picked, else `drop`. */
export const takesOf = (picks: Record<string, string>, keep: string): Record<string, "keep" | "drop"> =>
  Object.fromEntries(Object.entries(picks).map(([column, row]) => [column, row === keep ? "keep" : "drop"]));

/** The name of a row, from its name column; a row with no name is "Untitled". */
export const nameOfRow = (row: TableRow, column: string) => String(row.cells[column] ?? "") || "Untitled";
