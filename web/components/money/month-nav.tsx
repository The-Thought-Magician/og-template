"use client";

import { useRouter, useSearchParams } from "next/navigation";
import { validMonth, monthWords, shiftMonth, todayText, monthOf } from "@/lib/money";

/** The month in the address, or the current month when the address names none. */
export function useMonth(): string {
  const text = useSearchParams().get("month");
  return validMonth(text) ? text : monthOf(todayText());
}

/** Previous and next month, and the month in words. The month is in the address, so Back goes back a month. */
export function MonthNav({ ledger, show, month }: { ledger: string; show: string; month: string }) {
  const router = useRouter();
  const go = (by: number) => router.push(`/money/${ledger}?show=${show}&month=${shiftMonth(month, by)}`);
  return (
    <div className="mt-6 flex items-center gap-3">
      <button type="button" className="button-quiet shrink-0" aria-label="Previous month" onClick={() => go(-1)}>
        Previous
      </button>
      <h2 className="flex-1 text-center text-lg" aria-live="polite">
        {monthWords(month)}
      </h2>
      <button type="button" className="button-quiet shrink-0" aria-label="Next month" onClick={() => go(1)}>
        Next
      </button>
    </div>
  );
}
