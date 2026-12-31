"use client";

import { useRouter } from "next/navigation";
import { type FormEvent, useId, useState } from "react";
import { api, type Book, type BookTable, type TableColumn, type TableView, type ViewKind } from "@/lib/api";
import { BLANK_VIEW, groupable, measureFits, optionsOf, type ViewSpec } from "@/lib/table-views";
import { type Context, columnsById } from "@/lib/tables";
import type { BookAct } from "./use-book";
import { Talk } from "@/components/talk";

const KINDS: [ViewKind, string][] = [
  ["grid", "Grid"],
  ["board", "Board"],
  ["calendar", "Calendar"],
  ["gallery", "Gallery"],
  ["chart", "Chart"],
];
const CHARTS = [
  ["bar", "Bars"],
  ["line", "Line"],
  ["pie", "Pie"],
  ["number", "Number"],
];
const MEASURES = [
  ["count", "Count of rows"],
  ["filled", "Rows with a value"],
  ["empty", "Rows that are empty"],
  ["sum", "Sum"],
  ["average", "Average"],
  ["min", "Least"],
  ["max", "Greatest"],
  ["checked", "Ticked"],
];
const STEPS = [
  ["day", "Day"],
  ["week", "Week"],
  ["month", "Month"],
  ["year", "Year"],
];

/** A select of columns. An empty first choice says what it means: a choice, or none. */
function Pick({ label, value, columns, empty, onChange }: { label: string; value: string; columns: TableColumn[]; empty: string; onChange: (id: string) => void }) {
  return (
    <label className="flex flex-col gap-1">
      {label}
      <select className="input" value={value} onChange={(event) => onChange(event.target.value)}>
        <option value="">{empty}</option>
        {columns.map((column) => (
          <option key={column.id} value={column.id}>
            {column.title}
          </option>
        ))}
      </select>
    </label>
  );
}

/** A form for a new view. Each kind asks for what it needs, and the button stays off until all of it is chosen. */
export function NewView({ book, table, ctx, act }: { book: Book; table: BookTable; ctx: Context; act: BookAct }) {
  const router = useRouter();
  const id = useId();
  const [spec, setSpec] = useState<ViewSpec>(BLANK_VIEW);
  const find = columnsById(book);
  const set = (change: Partial<ViewSpec>) => setSpec({ ...spec, ...change });
  const columns = table.columns;
  const dates = columns.filter((column) => ctx.family(column) === "date");
  const options = optionsOf(spec, ctx.family, find);

  async function submit(event: FormEvent) {
    event.preventDefault();
    const sent = options!;
    const title = spec.title.trim();
    await act(
      () =>
        api<TableView>("POST", `/api/tables/${table.id}/views`, { title, kind: spec.kind, options: sent }).then((made) => {
          router.push(`/tables/${book.id}?table=${table.id}&view=${made.id}`);
        }),
      `Added the view ${title}.`,
    );
  }

  return (
    <form className="flex flex-col gap-3" aria-labelledby={id} onSubmit={submit}>
      <h3 id={id} className="text-base">
        New view
      </h3>
      <label className="flex flex-col gap-1">
        Name of the new view
        <input className="input" required maxLength={200} value={spec.title} onChange={(event) => set({ title: event.target.value })} />
        <Talk />
      </label>
      <label className="flex flex-col gap-1">
        Kind
        <select className="input" value={spec.kind} onChange={(event) => set({ kind: event.target.value as ViewKind })}>
          {KINDS.map(([value, words]) => (
            <option key={value} value={value}>
              {words}
            </option>
          ))}
        </select>
      </label>
      {spec.kind === "board" && <Pick label="Card column" value={spec.choice} columns={columns.filter((column) => column.kind === "choice")} empty="Choose a choice column" onChange={(choice) => set({ choice })} />}
      {spec.kind === "calendar" && (
        <>
          <Pick label="Date" value={spec.date} columns={dates} empty="Choose a date column" onChange={(date) => set({ date })} />
          <Pick label="End (optional)" value={spec.end} columns={dates} empty="No end" onChange={(end) => set({ end })} />
        </>
      )}
      {spec.kind === "gallery" && <Pick label="Picture" value={spec.cover} columns={columns.filter((column) => column.kind === "file")} empty="Choose a file column" onChange={(cover) => set({ cover })} />}
      {spec.kind === "chart" && (
        <>
          <label className="flex flex-col gap-1">
            Chart
            <select className="input" value={spec.chart} onChange={(event) => set({ chart: event.target.value })}>
              {CHARTS.map(([value, words]) => (
                <option key={value} value={value}>
                  {words}
                </option>
              ))}
            </select>
          </label>
          <label className="flex flex-col gap-1">
            Measure
            <select className="input" value={spec.measure} onChange={(event) => set({ measure: event.target.value, column: "" })}>
              {MEASURES.map(([value, words]) => (
                <option key={value} value={value}>
                  {words}
                </option>
              ))}
            </select>
          </label>
          {spec.measure !== "count" && (
            <Pick label="Measured column" value={spec.column} columns={columns.filter((column) => measureFits(spec.measure, ctx.family(column)))} empty="Choose a column" onChange={(column) => set({ column })} />
          )}
          <Pick label="Group by (optional)" value={spec.by} columns={columns.filter(groupable)} empty="No grouping" onChange={(by) => set({ by })} />
          <Pick label="Split by (optional)" value={spec.split} columns={columns.filter(groupable)} empty="No split" onChange={(split) => set({ split })} />
          <label className="flex flex-col gap-1">
            Step for dates
            <select className="input" value={spec.step} onChange={(event) => set({ step: event.target.value })}>
              <option value="">Choose a step</option>
              {STEPS.map(([value, words]) => (
                <option key={value} value={value}>
                  {words}
                </option>
              ))}
            </select>
          </label>
        </>
      )}
      <button className="button-quiet self-start" disabled={spec.title.trim() === "" || options === null}>
        Add the view
      </button>
    </form>
  );
}
