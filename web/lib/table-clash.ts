import type { TableColumn, TableRow } from "./api";

/** What this person saved in each cell, by row id and then by column id, as the server kept it. */
export type Ours = Map<string, Record<string, unknown>>;

/** A cell this person saved whose saved value is now another one. `mine` is what they saved. */
export type Clash = { row: string; column: TableColumn; mine: unknown; theirs: unknown };

const same = (left: unknown, right: unknown) => JSON.stringify(left ?? null) === JSON.stringify(right ?? null);

/** The cells that this person saved and that now hold another value: a later save by someone else replaced them. */
export function clashesOf(rows: TableRow[], ours: Ours, columns: TableColumn[]): Clash[] {
  const found: Clash[] = [];
  for (const row of rows) {
    const mine = ours.get(row.id);
    if (!mine) continue;
    for (const [id, value] of Object.entries(mine)) {
      const column = columns.find((item) => item.id === id);
      if (!column) continue;
      if (!same(value, row.cells[id])) found.push({ row: row.id, column, mine: value, theirs: row.cells[id] ?? null });
    }
  }
  return found;
}

/** The same record without this cell, so that the saved value stands. */
export function forget(ours: Ours, clash: Clash): Ours {
  const next = new Map(ours);
  const cells = { ...next.get(clash.row) };
  delete cells[clash.column.id];
  next.set(clash.row, cells);
  return next;
}
