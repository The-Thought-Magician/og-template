import { monthWords, moneyWords, type Ctx } from "@/lib/money";
import type { Summary } from "@/lib/api";

const WIDTH = 600;
const HEIGHT = 200;

/** Money in and money out by month, as bars, with the table of numbers under them. */
export function MonthBars({ ctx, rows }: { ctx: Ctx; rows: Summary["by_month"] }) {
  const money = (units: number) => moneyWords(units, ctx.ledger.currency, ctx.ledger.decimals);
  if (rows.length === 0) return <p className="mt-6">Nothing in this period. Pick another period above.</p>;
  const top = Math.max(1, ...rows.flatMap((row) => [row.income, row.spending]));
  const slot = WIDTH / rows.length;
  const height = (units: number) => Math.round((units * HEIGHT) / top);

  return (
    <div className="mt-6">
      <h3 className="text-base">Money by month</h3>
      <svg viewBox={`0 0 ${WIDTH} ${HEIGHT}`} role="img" aria-label="Money out and money in for each month. The table below has the numbers." className="mt-3 h-52 w-full max-w-3xl">
        {rows.map((row, index) => (
          <g key={row.month}>
            <rect x={index * slot + slot * 0.1} y={HEIGHT - height(row.spending)} width={slot * 0.35} height={height(row.spending)} style={{ fill: "var(--series-1)" }} />
            <rect x={index * slot + slot * 0.5} y={HEIGHT - height(row.income)} width={slot * 0.35} height={height(row.income)} style={{ fill: "var(--series-2)" }} />
          </g>
        ))}
      </svg>
      <table className="mt-4 w-full text-sm">
        <caption className="sr-only">Money by month</caption>
        <thead>
          <tr className="text-left">
            <th scope="col" className="py-2 pr-3">Month</th>
            <th scope="col" className="py-2 pr-3">Money in</th>
            <th scope="col" className="py-2">Money out</th>
          </tr>
        </thead>
        <tbody>
          {rows.map((row) => (
            <tr key={row.month} className="border-t border-border">
              <th scope="row" className="py-2 pr-3 text-left font-normal">{monthWords(row.month)}</th>
              <td className="py-2 pr-3 tabular-nums">{money(row.income)}</td>
              <td className="py-2 tabular-nums">{money(row.spending)}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
