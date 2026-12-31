import type { TableColumn, TableKind, TableView } from "@/lib/api";
import { type Family, OPERATORS } from "@/lib/tables";

/** One condition: a column, an operator and the value it takes. */
export type Condition = { column: string; op: string; value?: unknown };
/** Conditions and groups under one word: all of them or any of them. */
export type Group = { all: Node[] } | { any: Node[] };
export type Node = Condition | Group;
export type Sort = { column: string; dir: "asc" | "desc" };
/** What the bar edits. The search is not kept with a view. */
export type Draft = { filter: Group; sort: Sort[] };

/** A choice list, a link, a file and a lookup cannot be sorted. */
const UNSORTABLE: TableKind[] = ["choices", "link", "file", "lookup"];

export const EMPTY_DRAFT: Draft = { filter: { all: [] }, sort: [] };

export const isGroup = (node: Node): node is Group => "all" in node || "any" in node;

export const itemsOf = (group: Group): Node[] => ("all" in group ? group.all : group.any);

export const withItems = (group: Group, items: Node[]): Group => ("all" in group ? { all: items } : { any: items });

/** A view's filter as the bar edits it: a group. A bare condition counts as a group of one. */
export function groupOf(filter: Node | undefined): Group {
  if (!filter) return { all: [] };
  return isGroup(filter) ? filter : { all: [filter] };
}

/** The draft a view holds when it is saved. */
export function draftOf(view: TableView): Draft {
  return { filter: groupOf(view.options.filter as Node | undefined), sort: (view.options.sort as Sort[] | undefined) ?? [] };
}

/** The draft an address opens with: the filter and sort that an answer gave in its link. Anything that does not read as one is not used. */
export function draftFromAddress(text: string | null): Draft | null {
  if (text === null) return null;
  try {
    const draft = JSON.parse(text) as Partial<Draft>;
    return draft.filter && draft.sort ? { filter: groupOf(draft.filter), sort: draft.sort } : null;
  } catch {
    return null;
  }
}

export const sameDraft = (left: Draft, right: Draft) => JSON.stringify(left) === JSON.stringify(right);

export const isSortable = (column: TableColumn) => !UNSORTABLE.includes(column.kind);

/** The input a value takes: none, text, a number, a day, a period, or a list of ids. */
export type Shape = "none" | "text" | "number" | "day" | "within" | "ids";

export function shapeOf(family: Family, op: string): Shape {
  if (op === "empty" || op === "not_empty" || family === "file" || family === "checkbox") return "none";
  if (family === "date") return op === "within" ? "within" : "day";
  if (family === "number") return "number";
  if (family === "text") return "text";
  return "ids";
}

const FIRST_VALUE: Record<Shape, unknown> = { none: undefined, text: "", number: "", day: "", within: "today", ids: [] };

/** A condition with an operator. A tick box takes "true", as the only thing it can be. */
export function withOp(column: TableColumn, family: Family, op: string): Condition {
  if (family === "checkbox") return { column: column.id, op, value: true };
  return { column: column.id, op, value: FIRST_VALUE[shapeOf(family, op)] };
}

/** A new condition on a column, with the column's first operator. */
export function freshCondition(column: TableColumn, family: Family): Condition {
  return withOp(column, family, OPERATORS[family][0].op);
}

export const WITHIN: { value: string; words: string }[] = [
  { value: "today", words: "Today" },
  { value: "yesterday", words: "Yesterday" },
  { value: "tomorrow", words: "Tomorrow" },
  { value: "last_7_days", words: "The last 7 days" },
  { value: "next_7_days", words: "The next 7 days" },
  { value: "last_30_days", words: "The last 30 days" },
  { value: "next_30_days", words: "The next 30 days" },
  { value: "this_week", words: "This week" },
  { value: "this_month", words: "This month" },
  { value: "this_year", words: "This year" },
];

/** Replaces the item at an index. */
export function replaceAt<T>(list: T[], index: number, item: T): T[] {
  return list.map((old, at) => (at === index ? item : old));
}

/** The list without the item at an index. */
export function removeAt<T>(list: T[], index: number): T[] {
  return list.filter((_, at) => at !== index);
}
