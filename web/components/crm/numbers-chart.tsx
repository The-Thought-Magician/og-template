"use client";

import { ticksOf } from "@/lib/table-chart";
import { monthText } from "@/lib/crm-numbers";

// The drawing is 400 units wide, so the text stays near 12px on a phone and the chart is at most 26rem wide.
const WIDTH = 400;
const HEIGHT = 240;
const LEFT = 44;
const RIGHT = 12;
const TOP = 12;
const BOTTOM = 36;

/** Won and lost deals by month, as two bars each. The table beside it holds the same numbers. */
export function NumbersChart({ months }: { months: { month: string; won: number; lost: number }[] }) {
  const values = months.flatMap((item) => [item.won, item.lost]);
  const ticks = ticksOf(0, Math.max(0, ...values));
  const top = ticks[4];
  const slot = (WIDTH - LEFT - RIGHT) / months.length;
  const bar = slot * 0.35;
  const scale = (value: number) => HEIGHT - BOTTOM - (value / top) * (HEIGHT - BOTTOM - TOP);

  return (
    <div className="flex flex-col gap-2">
      <svg role="img" aria-label="Won and lost deals by month" viewBox={`0 0 ${WIDTH} ${HEIGHT}`} className="h-auto w-full max-w-[26rem]">
        {ticks.map((tick) => (
          <g key={tick}>
            <line x1={LEFT} x2={WIDTH - RIGHT} y1={scale(tick)} y2={scale(tick)} stroke="var(--border)" />
            <text x={LEFT - 8} y={scale(tick) + 4} textAnchor="end" fontSize="13" fill="var(--muted)">
              {Math.round(tick)}
            </text>
          </g>
        ))}
        {months.map((item, index) => {
          const start = LEFT + index * slot + slot * 0.15;
          return (
            <g key={item.month}>
              <rect x={start} y={scale(item.won)} width={bar} height={HEIGHT - BOTTOM - scale(item.won)} style={{ fill: "var(--series-1)" }} />
              <rect x={start + bar} y={scale(item.lost)} width={bar} height={HEIGHT - BOTTOM - scale(item.lost)} style={{ fill: "var(--series-2)" }} />
              <text x={start + bar} y={HEIGHT - BOTTOM + 16} textAnchor="middle" fontSize="13" fill="var(--muted)">
                {monthText(item.month)}
              </text>
            </g>
          );
        })}
      </svg>
      <p className="flex flex-wrap gap-4 text-sm">
        <span className="flex items-center gap-2">
          <span aria-hidden="true" className="inline-block size-3" style={{ background: "var(--series-1)" }} />
          Won
        </span>
        <span className="flex items-center gap-2">
          <span aria-hidden="true" className="inline-block size-3" style={{ background: "var(--series-2)" }} />
          Lost
        </span>
      </p>
    </div>
  );
}
