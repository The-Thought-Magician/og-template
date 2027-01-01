"use client";

import { dealCount, NO_STAGE } from "@/lib/crm-pipeline";

/** The deals with no stage, as the first column of the pipeline. Its count is of the deals read so far. */
export function NoStageColumn({ count, children }: { count: number; children: React.ReactNode }) {
  return (
    <section data-list-id={NO_STAGE} aria-labelledby="stage-none" className="panel flex w-72 shrink-0 flex-col gap-3 sm:w-80">
      <h3 id="stage-none" className="text-base">
        No stage
      </h3>
      <p className="text-sm">{dealCount(count)} with no stage yet. Move one to a stage to count it.</p>
      <ul className="flex flex-col gap-2">{children}</ul>
    </section>
  );
}
