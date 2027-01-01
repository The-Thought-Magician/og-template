"use client";

import Link from "next/link";
import { type Crm, type CrmStage, type TableRow } from "@/lib/api";

/**
 * A deal on the board: its name, its value, and a "Move to" choice for the keyboard. A drag starts on the card,
 * and the choice is the same move as a drop.
 */
export function DealCard({
  crm,
  row,
  title,
  money,
  stages,
  stageId,
  busy,
  editable,
  dragging,
  onStart,
  onChoose,
}: {
  crm: Crm;
  row: TableRow;
  title: string;
  money: string;
  stages: CrmStage[];
  /** The stage the card is in; null for a deal with no stage, which gets a choice that says so. */
  stageId: string | null;
  busy: boolean;
  /** A viewer has no choice and no drag: the column says the stage. */
  editable: boolean;
  dragging: boolean;
  onStart: (event: React.PointerEvent<HTMLLIElement>) => void;
  onChoose: (stageId: string) => void;
}) {
  const name = title || "Untitled deal";
  return (
    <li
      data-card-id={row.id}
      onPointerDown={editable ? onStart : undefined}
      className={`select-none rounded-md border border-border bg-background p-3 ${dragging ? "opacity-50" : ""}`}
    >
      <Link href={`/crm/${crm.id}/${row.id}`} className="link break-words font-medium">
        {name}
      </Link>
      <p className="mt-1 text-sm">{money}</p>
      {editable ? (
        <select
          className="input mt-2 min-h-11"
          aria-label={`Move ${name} to`}
          value={stageId ?? ""}
          disabled={busy}
          onChange={(event) => onChoose(event.target.value)}
        >
          {stageId === null && (
            <option value="" disabled>
              No stage yet
            </option>
          )}
          {stages.map((stage) => (
            <option key={stage.id} value={stage.id}>
              {stage.stage}
            </option>
          ))}
        </select>
      ) : null}
    </li>
  );
}
