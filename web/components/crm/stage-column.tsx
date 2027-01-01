"use client";

import { type CrmStage } from "@/lib/api";
import { daysText, moneyText } from "@/lib/crm";
import { dealCount } from "@/lib/crm-pipeline";

/** One stage of the pipeline: its count, total and expected value in words, the deals standing too long, and its deals. */
export function StageColumn({ stage, currency, staleDays, children }: { stage: CrmStage; currency: string; staleDays: number; children: React.ReactNode }) {
  const title = `stage-${stage.id}`;
  return (
    <section data-list-id={stage.id} aria-labelledby={title} className="panel flex w-72 shrink-0 flex-col gap-3 sm:w-80">
      <h3 id={title} className="text-base">
        {stage.stage}
      </h3>
      <p className="text-sm">
        {dealCount(stage.count)}, {moneyText(stage.total, currency)} in all, {moneyText(stage.expected, currency)} expected.
      </p>
      {stage.stale_count > 0 && (
        <div className="text-sm">
          <p>
            {dealCount(stage.stale_count)} stood longer than {daysText(staleDays)} in this stage.
          </p>
          <ul className="mt-1 list-disc pl-5">
            {stage.stale.map((deal) => (
              <li key={deal.id}>
                {deal.name}, {daysText(deal.days)}
              </li>
            ))}
          </ul>
        </div>
      )}
      <ul className="flex flex-col gap-2">{children}</ul>
    </section>
  );
}
