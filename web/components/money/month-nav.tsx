"use client";

import { useRouter, useSearchParams } from "next/navigation";
import { Icon } from "@/components/icon";
import { validMonth, monthWords, shiftMonth, todayText, monthOf } from "@/lib/money";

/** The month in the address, or the current month when the address names none. */
export function useMonth(): string {
  const text = useSearchParams().get("month");
  return validMonth(text) ? text : monthOf(todayText());
}

/**
 * Previous and next month, as icon buttons either side of the month's name. The month is in the address, so Back goes back a month.
 * `children` is the head's action, at the right of the row.
 */
export function MonthNav({ ledger, show, month, children }: { ledger: string; show: string; month: string; children?: React.ReactNode }) {
  const router = useRouter();
  const go = (by: number) => router.push(`/money/${ledger}?show=${show}&month=${shiftMonth(month, by)}`);
  return (
    <div className="mt-5 flex flex-wrap items-center gap-3">
      <div className="flex items-center gap-1">
        <button type="button" className="icon-button" aria-label="Previous month" onClick={() => go(-1)}>
          <Icon name="chevron-left" />
        </button>
        <h2 className="min-w-44 text-center text-base font-medium" aria-live="polite">
          {monthWords(month)}
        </h2>
        <button type="button" className="icon-button" aria-label="Next month" onClick={() => go(1)}>
          <Icon name="chevron-right" />
        </button>
      </div>
      {children && <div className="ml-auto">{children}</div>}
    </div>
  );
}
