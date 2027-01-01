import { useEffect, useRef } from "react";
import type { Summary } from "@/lib/api";
import { moneyWords, monthWords, type Ctx } from "@/lib/money";
import { ticksOf } from "@/lib/table-chart";

const WIDTH = 640;
const HEIGHT = 240;
const LEFT = 88;
const RIGHT = 16;
const TOP = 16;
const BOTTOM = 48;

/** A month's label under its pair of bars: the short name, with the year for January and the first month. */
function labelOf(month: string, first: boolean): string {
  const [year, number] = month.split("-").map(Number);
  const short = new Intl.DateTimeFormat(undefined, { month: "short", timeZone: "UTC" }).format(new Date(Date.UTC(year, number - 1, 1)));
  return first || number === 1 ? `${short} ${year}` : short;
}

/** Money in and money out by month: a pair of bars for each month, money in first as in the table, on one scale with the month under each pair. The table of numbers is below. */
export function MonthBars({ ctx, rows }: { ctx: Ctx; rows: Summary["by_month"] }) {
  const money = (units: number) => moneyWords(units, ctx.ledger.currency, ctx.ledger.decimals);
  // The chart is wider than a phone, so its box scrolls. It starts at the last month, so the newest pair of bars is in view.
  const box = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (box.current) box.current.scrollLeft = box.current.scrollWidth;
  }, [rows]);
  if (rows.length === 0) return <p className="mt-6">Nothing in this period. Pick another period above.</p>;
  const ticks = ticksOf(0, Math.max(0, ...rows.flatMap((row) => [row.income, row.spending])));
  const high = ticks[4];
  const scale = (units: number) => HEIGHT - BOTTOM - (units / high) * (HEIGHT - TOP - BOTTOM);
  const axis = (units: number) => new Intl.NumberFormat(undefined, { style: "currency", currency: ctx.ledger.currency, maximumFractionDigits: 0 }).format(units / 10 ** ctx.ledger.decimals);
  const slot = (WIDTH - LEFT - RIGHT) / rows.length;
  const bar = slot * 0.35;
  const base = scale(0);

  return (
    <div className="mt-6">
      <h3 className="text-base">Money by month</h3>
      <div ref={box} className="mt-3 overflow-x-auto">
        {/* Drawn at its own size, so the axis words are 12px. */}
        <svg role="img" aria-label="Money in and money out for each month. The table below has the numbers." viewBox={`0 0 ${WIDTH} ${HEIGHT}`} width={WIDTH} height={HEIGHT} className="block">
          {ticks.map((tick) => (
            <g key={tick}>
              <line x1={LEFT} x2={WIDTH - RIGHT} y1={scale(tick)} y2={scale(tick)} stroke="var(--border)" />
              <text x={LEFT - 8} y={scale(tick) + 4} textAnchor="end" fontSize="12" fill="var(--muted)">
                {axis(tick)}
              </text>
            </g>
          ))}
          {rows.map((row, index) => {
            const x = LEFT + index * slot + slot * 0.1;
            return (
              <g key={row.month}>
                <rect x={x} y={scale(row.income)} width={bar} height={base - scale(row.income)} style={{ fill: "var(--accent)" }} />
                <rect x={x + bar} y={scale(row.spending)} width={bar} height={base - scale(row.spending)} style={{ fill: "var(--series-2)" }} />
                <text x={x + bar} y={HEIGHT - BOTTOM + 18} textAnchor="middle" fontSize="12" fill="var(--foreground)">
                  {labelOf(row.month, index === 0)}
                </text>
              </g>
            );
          })}
        </svg>
      </div>
      <ul className="mt-2 flex flex-wrap gap-4 text-sm">
        <li className="flex items-center gap-2">
          <span aria-hidden="true" className="inline-block h-3 w-3 rounded-sm" style={{ background: "var(--accent)" }} />
          Money in
        </li>
        <li className="flex items-center gap-2">
          <span aria-hidden="true" className="inline-block h-3 w-3 rounded-sm" style={{ background: "var(--series-2)" }} />
          Money out
        </li>
      </ul>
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
              <td className="py-2 pr-3">{money(row.income)}</td>
              <td className="py-2">{money(row.spending)}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
