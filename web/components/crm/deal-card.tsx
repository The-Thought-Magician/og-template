"use client";

import Link from "next/link";
import { Icon } from "@/components/icon";
import { colourOf, initials } from "@/lib/presence";
import { type Crm, type CrmStage, type Person, type TableRow } from "@/lib/api";
import { daysText } from "@/lib/crm";
import { shortDay } from "@/lib/crm-pipeline";

/**
 * A deal on the board: its name, its company, its value, its close day and its owner. A drag starts on the card.
 * The "Move to" choice is a small menu in the corner: a native select laid over the icon, so that the system's own list opens.
 */
export function DealCard({
  crm,
  row,
  title,
  company,
  money,
  closeDay,
  late,
  owner,
  staleDays,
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
  /** The first company the deal is linked to, by name; empty when there is none. */
  company: string;
  money: string;
  /** The close day as `YYYY-MM-DD`, or null when it has none. */
  closeDay: string | null;
  /** True when the close day has passed and the deal is neither won nor lost. It is then shown in the danger colour. */
  late: boolean;
  owner: Person | undefined;
  /** The days the deal has stood in its stage, when it stood too long; null otherwise. */
  staleDays: number | null;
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
  const ownerName = owner ? (owner.name ?? owner.email) : "";
  return (
    <li
      data-card-id={row.id}
      onPointerDown={editable ? onStart : undefined}
      className={`group rounded-md border border-border bg-surface p-2.5 select-none ${dragging ? "opacity-50" : ""}`}
    >
      <div className="flex items-start gap-2">
        <div className="min-w-0 flex-1">
          <Link href={`/crm/${crm.id}/${row.id}`} className="font-medium break-words text-foreground no-underline hover:underline">
            {name}
          </Link>
          {company && <p className="mt-0.5 truncate text-xs text-muted">{company}</p>}
        </div>
        {editable && (
          <div className="relative size-7 shrink-0">
            <select
              className="peer absolute inset-0 size-full cursor-pointer opacity-0 disabled:cursor-default"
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
            <span
              aria-hidden="true"
              className="pointer-events-none flex size-full items-center justify-center rounded-md text-muted opacity-0 transition-opacity duration-150 group-focus-within:opacity-100 group-hover:opacity-100 peer-focus-visible:outline-2 peer-focus-visible:outline-offset-2 peer-focus-visible:outline-accent pointer-coarse:opacity-100 motion-reduce:transition-none"
            >
              <Icon name="ellipsis" />
            </span>
          </div>
        )}
      </div>
      {staleDays !== null && (
        <p className="mt-2 flex items-center gap-1.5 text-xs text-muted">
          <Icon name="clock" className="size-3.5" />
          {daysText(staleDays)} here
        </p>
      )}
      <div className="mt-2 flex flex-wrap items-center justify-between gap-x-2 gap-y-1">
        <p className="whitespace-nowrap text-sm">{money}</p>
        <div className="flex shrink-0 items-center gap-2">
          {closeDay && (
            <p className={`flex items-center gap-1 text-xs ${late ? "text-danger" : "text-muted"}`}>
              <span className="sr-only">Closes</span>
              {shortDay(closeDay)}
            </p>
          )}
          {owner && (
            <span role="img" aria-label={`Owner ${ownerName}`} className={`flex size-5 items-center justify-center rounded-full text-xs font-medium ${colourOf(owner.user_id)}`}>
              {initials(ownerName)}
            </span>
          )}
        </div>
      </div>
    </li>
  );
}
