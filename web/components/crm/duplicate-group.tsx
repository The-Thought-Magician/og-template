"use client";

import { useState } from "react";
import type { TableRow } from "@/lib/api";
import { nameOfRow } from "@/lib/crm-duplicates";

/**
 * One group of likely duplicates, with a comparison to offer. A group of two has one button. A longer group is picked from
 * two lists, where each row is told by its email or site, or by its place in the group when it has none.
 */
export function DuplicateGroup({
  rows,
  nameColumn,
  contactColumn,
  onCompare,
}: {
  rows: TableRow[];
  nameColumn: string;
  contactColumn: string;
  onCompare: (left: TableRow, right: TableRow) => void;
}) {
  const [first, setFirst] = useState(0);
  const [second, setSecond] = useState(1);

  if (rows.length === 2)
    return (
      <button type="button" className="button-quiet min-h-11 self-start" onClick={() => onCompare(rows[0], rows[1])}>
        Compare {nameOfRow(rows[0], nameColumn)} and {nameOfRow(rows[1], nameColumn)}
      </button>
    );

  const options = rows.map((row, index) => (
    <option key={row.id} value={index}>
      {nameOfRow(row, nameColumn)}, {String(row.cells[contactColumn] ?? "") || `row ${index + 1}`}
    </option>
  ));
  return (
    <div className="flex flex-col gap-2">
      <div className="flex flex-wrap items-end gap-2">
        <label className="flex flex-col gap-1">
          First
          <select className="input" value={first} onChange={(event) => setFirst(Number(event.target.value))}>
            {options}
          </select>
        </label>
        <label className="flex flex-col gap-1">
          Second
          <select className="input" value={second} onChange={(event) => setSecond(Number(event.target.value))}>
            {options}
          </select>
        </label>
        <button type="button" className="button-quiet min-h-11" disabled={first === second} onClick={() => onCompare(rows[first], rows[second])}>
          Compare
        </button>
      </div>
      {first === second && <p className="text-sm">Pick two different rows.</p>}
    </div>
  );
}
