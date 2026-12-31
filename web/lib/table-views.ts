import type { TableColumn, ViewKind } from "@/lib/api";
import type { Family } from "@/lib/tables";

/** What the new view form holds. Each kind reads only the fields it needs. */
export type ViewSpec = {
  title: string;
  kind: ViewKind;
  choice: string;
  date: string;
  end: string;
  cover: string;
  chart: string;
  measure: string;
  column: string;
  by: string;
  split: string;
  step: string;
};

export const BLANK_VIEW: ViewSpec = { title: "", kind: "grid", choice: "", date: "", end: "", cover: "", chart: "bar", measure: "count", column: "", by: "", split: "", step: "" };

/** Columns a view groups by or splits by: all but long text, file and lookup. */
export const groupable = (column: TableColumn) => !["long_text", "file", "lookup"].includes(column.kind);

/** Whether a column can be measured in a chart. Only a count takes no column, and it is never asked here. */
export function measureFits(measure: string, family: Family): boolean {
  if (measure === "checked") return family === "checkbox";
  if (measure === "sum" || measure === "average") return family === "number";
  if (measure === "min" || measure === "max") return family === "number" || family === "date";
  return true;
}

/**
 * The options a new view is made with, or null while the form lacks a field the kind needs. A chart's step is
 * kept only when its grouping or split is a date, as the server refuses it otherwise.
 */
export function optionsOf(spec: ViewSpec, family: (column: TableColumn) => Family, find: (id: string) => TableColumn): Record<string, unknown> | null {
  switch (spec.kind) {
    case "grid":
      return {};
    case "board":
      return spec.choice ? { by: spec.choice } : null;
    case "calendar":
      return spec.date ? { date: spec.date, ...(spec.end ? { end: spec.end } : {}) } : null;
    case "gallery":
      return spec.cover ? { cover: spec.cover } : null;
    case "chart":
      return chartOptions(spec, family, find);
  }
}

function chartOptions(spec: ViewSpec, family: (column: TableColumn) => Family, find: (id: string) => TableColumn): Record<string, unknown> | null {
  const options: Record<string, unknown> = { chart: spec.chart, measure: spec.measure };
  if (spec.measure !== "count") {
    if (!spec.column || !measureFits(spec.measure, family(find(spec.column)))) return null;
    options.column = spec.column;
  }
  if (spec.by) options.by = spec.by;
  if (spec.split) options.split = spec.split;
  const dated = [spec.by, spec.split].some((id) => id !== "" && family(find(id)) === "date");
  if (!dated) return options;
  if (!spec.step) return null;
  options.step = spec.step;
  return options;
}
