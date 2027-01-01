import { moneyWords, type Ctx } from "@/lib/money";
import { pieSlices, slicePath } from "@/lib/table-chart";
import type { Summary } from "@/lib/api";

const RADIUS = 50;
const TAU = 2 * Math.PI;

/** Spending by category as a pie with the table of numbers beside it. Past twelve slices the rest are added up as Others. */
export function CategoryPie({ ctx, rows }: { ctx: Ctx; rows: Summary["by_category"] }) {
  const money = (units: number) => moneyWords(units, ctx.ledger.currency, ctx.ledger.decimals);
  const spending = rows.filter((row) => row.kind === "spending" && row.total > 0);
  const { slices, others } = pieSlices(spending.map((row) => ({ label: row.title, value: row.total })));
  const total = slices.reduce((sum, slice) => sum + slice.value, 0);
  if (total === 0) return <p className="mt-6">Nothing spent in this period. Pick another period above.</p>;

  // Each slice starts where the one before it ends, in radians clockwise from the top.
  const paths = slices.map((slice, index) => {
    const start = (slices.slice(0, index).reduce((sum, item) => sum + item.value, 0) * TAU) / total;
    return { slice, index, start, end: start + (slice.value * TAU) / total };
  });

  return (
    <div className="mt-6">
      <h3 className="text-base">Spending by category</h3>
      <div className="mt-3 flex flex-wrap items-start gap-6">
        <svg viewBox={`0 0 ${RADIUS * 2} ${RADIUS * 2}`} role="img" aria-label="Spending by category. The table below has the numbers." className="size-52 shrink-0">
          {paths.map(({ slice, index, start, end }) =>
            slices.length === 1 ? (
              <circle key={slice.label} cx={RADIUS} cy={RADIUS} r={RADIUS} style={{ fill: `var(--series-${(index % 6) + 1})` }} />
            ) : (
              <path key={slice.label} d={slicePath(RADIUS, RADIUS, RADIUS, start, end)} style={{ fill: `var(--series-${(index % 6) + 1})` }} />
            ),
          )}
        </svg>
        <div className="min-w-64 flex-1">
          <table className="w-full text-sm">
            <caption className="sr-only">Spending by category</caption>
            <thead>
              <tr className="text-left">
                <th scope="col" className="py-2 pr-3">Category</th>
                <th scope="col" className="py-2">Spent</th>
              </tr>
            </thead>
            <tbody>
              {slices.map((slice) => (
                <tr key={slice.label} className="border-t border-border">
                  <th scope="row" className="py-2 pr-3 text-left font-normal">{slice.label}</th>
                  <td className="py-2 tabular-nums">{money(slice.value)}</td>
                </tr>
              ))}
            </tbody>
          </table>
          {others > 0 && <p className="mt-2 text-sm text-muted">Others holds {others} smaller categories.</p>}
        </div>
      </div>
    </div>
  );
}
