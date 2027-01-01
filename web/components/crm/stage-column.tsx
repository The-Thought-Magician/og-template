"use client";

import { Icon } from "@/components/icon";
import { type CrmStage } from "@/lib/api";
import { daysText, moneyShort } from "@/lib/crm";
import { dealCount } from "@/lib/crm-pipeline";

/** A column of the board. Five of them fit side by side in 1000px; on a phone each is most of the width. */
export const COLUMN = "flex w-[82%] shrink-0 snap-start flex-col gap-3 rounded-lg bg-border/25 p-2 sm:w-auto sm:min-w-44 sm:flex-1";

/**
 * One stage of the pipeline: its count, its total and expected value, the deals standing too long, and its deals.
 * `onAdd` is given only to someone who may add a deal. An empty column says so in place of its deals.
 */
export function StageColumn({
  stage,
  dot,
  currency,
  staleDays,
  empty,
  onAdd,
  children,
}: {
  stage: CrmStage;
  /** The colour class of the dot in the head. */
  dot: string;
  currency: string;
  staleDays: number;
  empty: boolean;
  onAdd?: () => void;
  children: React.ReactNode;
}) {
  const title = `stage-${stage.id}`;
  return (
    <section data-list-id={stage.id} aria-labelledby={title} className={COLUMN}>
      <div className="flex min-h-9 items-center justify-between gap-2">
        <div className="min-w-0">
          <h3 id={title} className="flex items-center gap-2 text-sm font-medium">
            <span aria-hidden="true" className={`size-2 shrink-0 rounded-full ${dot}`} />
            {stage.stage}
            <span className="font-normal text-muted">{stage.count}</span>
          </h3>
        </div>
        {onAdd && (
          <button type="button" className="icon-button" aria-label={`New deal in ${stage.stage}`} onClick={onAdd}>
            <Icon name="plus" />
          </button>
        )}
      </div>
      <div className="-mt-2 text-xs text-muted">
        <p className="text-foreground">{moneyShort(stage.total, currency)}</p>
        <p>{moneyShort(stage.expected, currency)} expected</p>
      </div>
      {stage.stale_count > 0 && (
        <p className="flex items-start gap-1.5 text-xs text-muted">
          <Icon name="clock" className="mt-px size-3.5" />
          <span>
            {dealCount(stage.stale_count)} stood longer than {daysText(staleDays)}.
          </span>
        </p>
      )}
      <ul className="flex flex-col gap-2">{children}</ul>
      {empty && <p className="px-1 text-xs text-muted">No deals</p>}
    </section>
  );
}
