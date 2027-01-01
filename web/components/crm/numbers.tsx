"use client";

import { useEffect, useState } from "react";
import { useSession } from "@/components/session";
import { type ApiError, type Crm, type CrmNumbers, crmApi } from "@/lib/api";
import { daysText, moneyText } from "@/lib/crm";
import { monthText, shareText } from "@/lib/crm-numbers";
import { NumbersChart } from "./numbers-chart";

/** Won and lost deals by month, the share won, the mean days to win, and each person's won and lost deals. */
export function Numbers({ crm }: { crm: Crm }) {
  const { fail } = useSession();
  const [numbers, setNumbers] = useState<CrmNumbers | null>(null);
  const [error, setError] = useState("");

  useEffect(() => {
    crmApi.numbers(crm.id).then(setNumbers, (failure: ApiError) => setError(fail(failure)));
  }, [crm.id, fail]);

  return (
    <section aria-labelledby="numbers-title" className="flex flex-col gap-8">
      <h2 id="numbers-title" className="text-base">
        Numbers
      </h2>
      {error && <p role="alert">{error}</p>}
      {!numbers && !error && <p role="status">Loading</p>}
      {numbers && (
        <>
          <dl className="grid divide-y divide-border rounded-lg border border-border sm:grid-cols-2 sm:divide-x sm:divide-y-0">
            <div className="flex flex-col gap-1 p-4">
              <dt className="text-xs text-muted">Share won</dt>
              <dd className="text-xl tabular-nums">{numbers.share_won === null ? "No deal is decided yet." : shareText(numbers.share_won)}</dd>
            </div>
            <div className="flex flex-col gap-1 p-4">
              <dt className="text-xs text-muted">Mean days to win</dt>
              <dd className="text-xl tabular-nums">{numbers.mean_days_to_win === null ? "No deal is won yet." : daysText(numbers.mean_days_to_win)}</dd>
            </div>
          </dl>
          {numbers.months.length === 0 ? (
            <p>No deal is won or lost yet.</p>
          ) : (
            <>
              <NumbersChart months={numbers.months} />
              <div className="overflow-x-auto">
                <table className="text-sm tabular-nums">
                  <caption className="mb-2 text-left font-medium">Won and lost by month</caption>
                  <thead>
                    <tr>
                      <th scope="col" className="whitespace-nowrap pr-4 text-left">Month</th>
                      <th scope="col" className="whitespace-nowrap pr-4 text-right">Won</th>
                      <th scope="col" className="whitespace-nowrap pr-4 text-right">Lost</th>
                      <th scope="col" className="whitespace-nowrap pr-4 text-right">Value won</th>
                      <th scope="col" className="whitespace-nowrap text-right">Value lost</th>
                    </tr>
                  </thead>
                  <tbody>
                    {numbers.months.map((item) => (
                      <tr key={item.month}>
                        <th scope="row" className="whitespace-nowrap py-1 pr-4 text-left font-normal">
                          {monthText(item.month)}
                        </th>
                        <td className="whitespace-nowrap pr-4 text-right">{item.won}</td>
                        <td className="whitespace-nowrap pr-4 text-right">{item.lost}</td>
                        <td className="whitespace-nowrap pr-4 text-right">{moneyText(item.won_total, crm.currency)}</td>
                        <td className="whitespace-nowrap text-right">{moneyText(item.lost_total, crm.currency)}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </>
          )}
          <div className="overflow-x-auto">
            <table className="text-sm tabular-nums">
              <caption className="mb-2 text-left font-medium">By person</caption>
              <thead>
                <tr>
                  <th scope="col" className="whitespace-nowrap pr-4 text-left">Owner</th>
                  <th scope="col" className="whitespace-nowrap pr-4 text-right">Won</th>
                  <th scope="col" className="whitespace-nowrap text-right">Lost</th>
                </tr>
              </thead>
              <tbody>
                {numbers.by_person.map((person, index) => (
                  <tr key={index}>
                    <th scope="row" className="whitespace-nowrap py-1 pr-4 text-left font-normal">
                      {person.name}
                    </th>
                    <td className="whitespace-nowrap pr-4 text-right">{person.won}</td>
                    <td className="whitespace-nowrap text-right">{person.lost}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </>
      )}
    </section>
  );
}
