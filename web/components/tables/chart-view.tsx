"use client";

import { useId, useState } from "react";
import type { BookTable, TableColumn, TableSummary, TableView } from "@/lib/api";
import type { Draft } from "@/lib/table-filter";
import { type Context, keyText } from "@/lib/tables";
import { pieSlices, slicePath, ticksOf } from "@/lib/table-chart";
import { useSummary } from "./use-summary";

const MEASURE: Record<string, string> = { count: "Count", filled: "Filled", empty: "Empty", sum: "Sum", average: "Average", min: "Least", max: "Greatest", checked: "Ticked" };
const WIDTH = 640;
const HEIGHT = 320;
const LEFT = 64;
const RIGHT = 16;
const TOP = 24;
const BOTTOM = 72;

type Cell = { category: number; series: number; text: string; value: number | null };
type Slot = { id: string; label: string };
type Plot = { categories: Slot[]; series: Slot[]; cells: Cell[] };

const format = (value: number) => new Intl.NumberFormat(undefined, { maximumFractionDigits: 2 }).format(value);
const colour = (index: number) => `var(--series-${(index % 6) + 1})`;

/** A measure as the summary gives it: a number as it is, text as a number when it reads as one, and no number otherwise. */
function plotted(value: unknown): number | null {
  if (typeof value === "number") return value;
  if (typeof value !== "string" || value.trim() === "") return null;
  const number = Number(value);
  return Number.isNaN(number) ? null : number;
}

/** The place of a key in a list, added to the end when it is new. Keys are compared by their id, so two groups never share one. */
function slotOf(list: Slot[], key: unknown, label: string): number {
  const id = JSON.stringify(key ?? null);
  const found = list.findIndex((item) => item.id === id);
  if (found >= 0) return found;
  list.push({ id, label });
  return list.length - 1;
}

/** The categories, the series and each measured cell of a summary, in the order the summary gives them. */
function plotOf(summary: TableSummary, by: TableColumn | undefined, split: TableColumn | undefined, ctx: Context): Plot {
  const categories: Slot[] = [];
  const series: Slot[] = [];
  const cells: Cell[] = [];
  for (const group of summary.groups) {
    const category = slotOf(categories, group.key, by ? keyText(by, group.key, ctx) : "All rows");
    const line = slotOf(series, group.split, split ? keyText(split, group.split, ctx) : "All rows");
    const text = String(group.values[0] ?? "");
    cells.push({ category, series: line, text: text === "" ? "No value" : text, value: plotted(group.values[0]) });
  }
  return { categories, series, cells };
}

type Props = { table: BookTable; view: TableView; ctx: Context; version: number; draft: Draft; search: string };

/** A chart of a table: a number, or bars, a line or a pie by a column. Each chart has its data as a table under a button. */
export function ChartView({ table, view, ctx, version, draft, search }: Props) {
  const by = table.columns.find((column) => column.id === view.options.by);
  const split = table.columns.find((column) => column.id === view.options.split);
  const column = table.columns.find((item) => item.id === view.options.column);
  const summary = useSummary(
    table.id,
    {
      filter: draft.filter,
      search: search || undefined,
      by: by?.id,
      split: split?.id,
      step: view.options.step === undefined ? undefined : String(view.options.step),
      measures: [{ measure: String(view.options.measure), column: column?.id }],
    },
    version,
  );

  return (
    <section aria-label="Chart" className="flex flex-col gap-4">
      <h2 className="text-lg font-medium">{view.title}</h2>
      {summary.error && <p role="alert">{summary.error}</p>}
      {summary.loading && <p role="status">Loading</p>}
      {summary.summary && <ChartDraw table={table} view={view} ctx={ctx} summary={summary.summary} />}
    </section>
  );
}

/** The chart of a summary, with how many groups are left out and its data as a table under a button. The public view draws with it too. */
export function ChartDraw({ table, view, ctx, summary, words }: { table: BookTable; view: TableView; ctx: Context; summary: TableSummary; words?: string }) {
  const tableId = useId();
  const [showTable, setShowTable] = useState(false);
  const kind = String(view.options.chart);
  const measure = String(view.options.measure);
  const by = table.columns.find((column) => column.id === view.options.by);
  const split = table.columns.find((column) => column.id === view.options.split);
  const column = table.columns.find((item) => item.id === view.options.column);
  const plot = plotOf(summary, by, split, ctx);
  // An answer of the AI names its measure in words; a view names its measure by its options.
  const measured = words ?? (column ? `${MEASURE[measure]} of ${column.title}` : MEASURE[measure]);

  return (
    <>
      {kind === "number" ? (
        <p className="text-5xl font-medium">{plot.cells[0]?.text ?? "No value"}</p>
      ) : plot.cells.length === 0 ? (
        <p className="text-muted">No rows to show.</p>
      ) : kind === "pie" ? (
        <Pie plot={plot} by={by} measured={measured} />
      ) : (
        <Bars kind={kind} plot={plot} by={by} measured={measured} />
      )}
      {summary.more > 0 && <p role="status">{`${summary.more} ${summary.more === 1 ? "group is" : "groups are"} left out.`}</p>}
      <div>
        <button type="button" className="button-quiet" aria-expanded={showTable} aria-controls={tableId} onClick={() => setShowTable(!showTable)}>
          {showTable ? "Hide the data" : "Show the data as a table"}
        </button>
      </div>
      <div id={tableId} hidden={!showTable}>
        {showTable && <DataTable title={view.title} plot={plot} by={by} split={split} measured={measured} />}
      </div>
    </>
  );
}

/** The bars or the line of a chart, on one scale from the least to the most, with each value written on its bar or point. */
function Bars({ kind, plot, by, measured }: { kind: string; plot: Plot; by: TableColumn | undefined; measured: string }) {
  const values = plot.cells.map((cell) => cell.value ?? 0);
  const ticks = ticksOf(Math.min(0, ...values), Math.max(0, ...values));
  const low = ticks[0];
  const high = ticks[4];
  const height = HEIGHT - TOP - BOTTOM;
  const scale = (value: number) => HEIGHT - BOTTOM - ((value - low) / (high - low)) * height;
  const slot = (WIDTH - LEFT - RIGHT) / plot.categories.length;
  const bar = (slot * 0.7) / plot.series.length;
  const centre = (category: number) => LEFT + (category + 0.5) * slot;
  const base = scale(0);

  return (
    <div className="overflow-x-auto">
      <svg role="img" aria-label={`${measured} by ${by ? by.title : "all rows"}`} viewBox={`0 0 ${WIDTH} ${HEIGHT}`} className="h-auto w-full min-w-[480px]">
        {ticks.map((tick) => (
          <g key={tick}>
            <line x1={LEFT} x2={WIDTH - RIGHT} y1={scale(tick)} y2={scale(tick)} stroke="var(--border)" />
            <text x={LEFT - 8} y={scale(tick) + 4} textAnchor="end" fontSize="12" fill="var(--muted)">
              {format(tick)}
            </text>
          </g>
        ))}
        <text x={LEFT} y={TOP - 8} fontSize="12" fill="var(--muted)">
          {measured}
        </text>
        <text x={(WIDTH + LEFT) / 2} y={HEIGHT - 8} textAnchor="middle" fontSize="12" fill="var(--muted)">
          {by ? by.title : "All rows"}
        </text>
        {kind === "bar" &&
          plot.cells.map((cell) => {
            const x = LEFT + cell.category * slot + slot * 0.15 + cell.series * bar;
            const top = cell.value === null ? base : Math.min(scale(cell.value), base);
            const size = cell.value === null ? 0 : Math.abs(scale(cell.value) - base);
            return (
              <g key={`${cell.category}-${cell.series}`}>
                <rect x={x} y={top} width={bar} height={size} style={{ fill: colour(cell.series) }} />
                <text x={x + bar / 2} y={top - 4} textAnchor="middle" fontSize="11" fill="var(--foreground)">
                  {cell.text}
                </text>
              </g>
            );
          })}
        {kind === "line" &&
          plot.series.map((line, index) => {
            const points = plot.cells.filter((cell) => cell.series === index && cell.value !== null).sort((a, b) => a.category - b.category);
            return (
              <g key={line.id}>
                <polyline fill="none" strokeWidth="2" style={{ stroke: colour(index) }} points={points.map((cell) => `${centre(cell.category)},${scale(cell.value!)}`).join(" ")} />
                {points.map((cell) => (
                  <g key={cell.category}>
                    <circle cx={centre(cell.category)} cy={scale(cell.value!)} r="4" style={{ fill: colour(index) }} />
                    <text x={centre(cell.category)} y={scale(cell.value!) - 8} textAnchor="middle" fontSize="11" fill="var(--foreground)">
                      {cell.text}
                    </text>
                  </g>
                ))}
              </g>
            );
          })}
        {plot.categories.map((category, index) => (
          <text key={category.id} x={centre(index)} y={HEIGHT - BOTTOM + 18} textAnchor="middle" fontSize="12" fill="var(--foreground)">
            {category.label}
          </text>
        ))}
      </svg>
      <Legend series={plot.series} shown={plot.series.length > 1} />
    </div>
  );
}

/** The names of the series with their colours, when there are several. The colour is never the only sign: the names are written. */
function Legend({ series, shown }: { series: Slot[]; shown: boolean }) {
  if (!shown) return null;
  return (
    <ul className="mt-2 flex flex-wrap gap-4 text-sm">
      {series.map((line, index) => (
        <li key={line.id} className="flex items-center gap-2">
          <span aria-hidden="true" className="inline-block h-3 w-3 rounded-sm" style={{ background: colour(index) }} />
          {line.label}
        </li>
      ))}
    </ul>
  );
}

/** A pie of the first series: at most PIE_SLICES slices, the rest in "Others", each named with its share in words. */
function Pie({ plot, by, measured }: { plot: Plot; by: TableColumn | undefined; measured: string }) {
  const items = plot.cells.filter((cell) => cell.series === 0 && cell.value !== null && cell.value > 0).map((cell) => ({ label: plot.categories[cell.category].label, value: cell.value! }));
  const { slices, others } = pieSlices(items);
  const total = slices.reduce((sum, slice) => sum + slice.value, 0);
  const cx = 120;
  const cy = 120;
  const radius = 100;
  let angle = 0;

  if (total <= 0) return <p className="text-muted">No values to draw.</p>;
  return (
    <div className="flex flex-col gap-4 sm:flex-row sm:items-center">
      <svg role="img" aria-label={`${measured} by ${by ? by.title : "all rows"}`} viewBox="0 0 240 240" className="h-60 w-60 shrink-0">
        {slices.length === 1 ? (
          <circle cx={cx} cy={cy} r={radius} style={{ fill: colour(0) }} />
        ) : (
          slices.map((slice, index) => {
            const start = angle;
            angle += (slice.value / total) * 2 * Math.PI;
            return <path key={`${slice.label}-${index}`} d={slicePath(cx, cy, radius, start, angle)} style={{ fill: colour(index) }} />;
          })
        )}
      </svg>
      <div className="flex flex-col gap-2">
        <ul className="flex flex-col gap-1 text-sm">
          {slices.map((slice, index) => (
            <li key={`${slice.label}-${index}`} className="flex items-center gap-2">
              <span aria-hidden="true" className="inline-block h-3 w-3 rounded-sm" style={{ background: colour(index) }} />
              {`${slice.label}: ${format(slice.value)} (${format((slice.value / total) * 100)}%)`}
            </li>
          ))}
        </ul>
        {others > 0 && <p className="text-sm text-muted">{`${others} ${others === 1 ? "group is" : "groups are"} in Others.`}</p>}
        {plot.series.length > 1 && <p className="text-sm text-muted">A pie draws the first split value only. The table has them all.</p>}
      </div>
    </div>
  );
}

/** The data of a chart, as a table with a row for each group. */
function DataTable({ title, plot, by, split, measured }: { title: string; plot: Plot; by: TableColumn | undefined; split: TableColumn | undefined; measured: string }) {
  return (
    <table className="w-full border-collapse text-sm">
      <caption className="mb-2 text-left font-medium">{title}</caption>
      <thead>
        <tr>
          <th scope="col" className="border border-border p-2 text-left font-medium">
            {by ? by.title : "Rows"}
          </th>
          {plot.series.map((line) => (
            <th key={line.id} scope="col" className="border border-border p-2 text-left font-medium">
              {split ? line.label : measured}
            </th>
          ))}
        </tr>
      </thead>
      <tbody>
        {plot.categories.map((category, row) => (
          <tr key={category.id}>
            <th scope="row" className="border border-border p-2 text-left font-normal">
              {category.label}
            </th>
            {plot.series.map((_, index) => (
              <td key={index} className="border border-border p-2">
                {plot.cells.find((cell) => cell.category === row && cell.series === index)?.text ?? "No value"}
              </td>
            ))}
          </tr>
        ))}
      </tbody>
    </table>
  );
}
