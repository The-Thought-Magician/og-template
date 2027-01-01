import type { Book, BookTable, FormulaResult, Person, TableColumn, TableKind, TableView } from "@/lib/api";

/** The name of each kind as the people see it in a menu. */
export const KIND_NAMES: Record<TableKind, string> = {
  text: "Text",
  long_text: "Long text",
  number: "Number",
  checkbox: "Checkbox",
  date: "Date",
  choice: "Choice",
  choices: "Choices",
  person: "Person",
  url: "URL",
  email: "Email",
  phone: "Phone",
  rating: "Rating",
  file: "File",
  link: "Link to another table",
  created_at: "Created time",
  updated_at: "Last updated time",
  created_by: "Created by",
  formula: "Formula",
  lookup: "Lookup",
  rollup: "Rollup",
};

/** Kinds that hold no cells: each value is worked out when it is read, and no one can type it. */
export const WORKED_OUT: TableKind[] = ["created_at", "updated_at", "created_by", "formula", "lookup", "rollup"];

export const isWorkedOut = (kind: TableKind) => WORKED_OUT.includes(kind);

/** The kinds the first column of a table may have. */
export const NAME_KINDS: TableKind[] = ["text", "number", "date", "formula"];

/** The family of a column decides which operators, sorts and searches apply to it. */
export type Family = "text" | "number" | "date" | "checkbox" | "choice" | "choices" | "file";

const RESULT: Record<FormulaResult, Family> = { text: "text", number: "number", checkbox: "checkbox", date: "date", moment: "date" };

/** The family of a column, as the server reads it: a formula by its result, a rollup by its count. */
export function familyOf(column: TableColumn, find: (id: string) => TableColumn): Family {
  const { kind, options } = column;
  switch (kind) {
    case "number":
    case "rating":
      return "number";
    case "checkbox":
      return "checkbox";
    case "date":
    case "created_at":
    case "updated_at":
      return "date";
    case "choice":
    case "person":
    case "created_by":
      return "choice";
    case "choices":
    case "link":
      return "choices";
    case "file":
      return "file";
    case "formula":
      return RESULT[options.result as FormulaResult];
    case "rollup":
      // A least or greatest takes the family of the column it reads.
      if (options.count === "min" || options.count === "max") return familyOf(find(String(options.column)), find);
      return "number";
    default:
      // Text kinds and a lookup, which reads as text.
      return "text";
  }
}

/** The map from a column id to its column, over every table of the book. */
export function columnsById(book: Book): (id: string) => TableColumn {
  return columnLookup(book.tables.flatMap((table) => table.columns));
}

/** The column with an id, from a list of columns that holds it. */
export function columnLookup(columns: TableColumn[]): (id: string) => TableColumn {
  const all = new Map(columns.map((column) => [column.id, column] as const));
  return (id) => all.get(id)!;
}

export type Operator = { op: string; words: string };

const EMPTY: Operator[] = [
  { op: "empty", words: "is empty" },
  { op: "not_empty", words: "is not empty" },
];

/** The operators each family takes, each with its words. */
export const OPERATORS: Record<Family, Operator[]> = {
  text: [
    { op: "is", words: "is" },
    { op: "is_not", words: "is not" },
    { op: "contains", words: "contains" },
    { op: "not_contains", words: "does not contain" },
    { op: "starts", words: "starts with" },
    { op: "ends", words: "ends with" },
    ...EMPTY,
  ],
  number: [
    { op: "=", words: "is" },
    { op: "!=", words: "is not" },
    { op: "<", words: "is less than" },
    { op: "<=", words: "is at most" },
    { op: ">", words: "is more than" },
    { op: ">=", words: "is at least" },
    ...EMPTY,
  ],
  date: [
    { op: "is", words: "is" },
    { op: "before", words: "is before" },
    { op: "after", words: "is after" },
    { op: "on_or_before", words: "is on or before" },
    { op: "on_or_after", words: "is on or after" },
    { op: "within", words: "is within" },
    ...EMPTY,
  ],
  checkbox: [{ op: "is", words: "is ticked" }],
  choice: [
    { op: "any_of", words: "is one of" },
    { op: "none_of", words: "is none of" },
    ...EMPTY,
  ],
  choices: [
    { op: "any_of", words: "has any of" },
    { op: "none_of", words: "has none of" },
    { op: "all_of", words: "has all of" },
    ...EMPTY,
  ],
  file: [
    { op: "empty", words: "has no files" },
    { op: "not_empty", words: "has a file" },
  ],
};

/** Where the view's list option (hidden or order) keeps its column ids. */
function listOption(view: TableView, key: string): string[] {
  return (view.options[key] as string[] | undefined) ?? [];
}

/** Every column of the table in the view's order. Columns the order does not name keep their place after the others. */
export function orderedColumns(table: BookTable, view: TableView): TableColumn[] {
  const order = listOption(view, "order");
  const rank = (id: string) => (order.includes(id) ? order.indexOf(id) : order.length);
  return [...table.columns].sort((a, b) => rank(a.id) - rank(b.id));
}

/** The columns a view shows, in its order. The first column of the table always shows. */
export function shownColumns(table: BookTable, view: TableView): TableColumn[] {
  const hidden = new Set(listOption(view, "hidden"));
  return orderedColumns(table, view).filter((column) => column.id === table.columns[0].id || !hidden.has(column.id));
}

export const DEFAULT_WIDTH = 180;
export const WIDTH_LIMITS = { min: 60, max: 800 };

export function widthOf(view: TableView, columnId: string): number {
  return (view.options.widths as Record<string, number> | undefined)?.[columnId] ?? DEFAULT_WIDTH;
}

/** A row's height in pixels for the view's height. The grid counts rows by it. The medium row is the default, and is 36px to read calm and compact. */
export const ROW_HEIGHT = { short: 32, medium: 36, tall: 96 } as const;

export function rowHeightOf(view: TableView): number {
  return ROW_HEIGHT[(view.options.height as keyof typeof ROW_HEIGHT | undefined) ?? "medium"];
}

/**
 * What a cell needs to be read or written: the zone of the person, the team's people and a column's family.
 * On the public page (`shared`) the cells are already public: a person's cell holds the name, a file cell the count
 * of its files and a link cell the names of its rows.
 */
export type Context = { zone: string; people: Person[]; family: (column: TableColumn) => Family; shared?: boolean };

export function contextOf(book: Book, zone: string): Context {
  const find = columnsById(book);
  return { zone, people: book.people, family: (column) => familyOf(column, find) };
}

const pad = (value: number) => String(value).padStart(2, "0");

/** The wall clock of a time in a zone. */
function wallParts(time: number, zone: string) {
  const parts = new Intl.DateTimeFormat("en-US", { timeZone: zone, hourCycle: "h23", year: "numeric", month: "numeric", day: "numeric", hour: "numeric", minute: "numeric" }).formatToParts(new Date(time));
  const part = (type: string) => Number(parts.find((item) => item.type === type)!.value);
  return { year: part("year"), month: part("month"), day: part("day"), hour: part("hour"), minute: part("minute") };
}

/** A moment as the text a datetime-local field takes, in the zone. */
export function zonedInput(iso: string, zone: string): string {
  const at = wallParts(Date.parse(iso), zone);
  return `${at.year}-${pad(at.month)}-${pad(at.day)}T${pad(at.hour)}:${pad(at.minute)}`;
}

/** A wall clock in the zone, as "2026-07-01T10:00", back to an ISO time with its zone. */
export function fromZoned(local: string, zone: string): string {
  const wall = Date.parse(`${local}:00Z`);
  const at = wallParts(wall, zone);
  const shown = Date.UTC(at.year, at.month - 1, at.day, at.hour, at.minute);
  return new Date(wall + (wall - shown)).toISOString();
}

export function dayText(day: string): string {
  return new Date(`${day}T00:00:00Z`).toLocaleDateString(undefined, { timeZone: "UTC", dateStyle: "medium" });
}

export function momentText(iso: string, zone: string): string {
  return new Date(iso).toLocaleString(undefined, { timeZone: zone, dateStyle: "medium", timeStyle: "short" });
}

export function numberText(text: string, options: Record<string, unknown>): string {
  const digits = Number(options.decimals ?? 0);
  const shown = new Intl.NumberFormat(undefined, { minimumFractionDigits: digits, maximumFractionDigits: digits }).format(Number(text));
  const sign = String(options.sign ?? "");
  if (sign === "%") return `${shown}%`;
  return sign ? `${sign}${shown}` : shown;
}

export function choiceName(column: TableColumn, id: string): string {
  const choices = (column.options.choices as { id: string; name: string }[] | undefined) ?? [];
  return choices.find((choice) => choice.id === id)?.name ?? "Removed choice";
}

function personLabel(people: Person[], id: string): string {
  const found = people.find((person) => person.user_id === id);
  if (!found) return "Former member";
  return found.name ?? "Team member";
}

/** A value that is worked out, shown as its family says: a day, a moment, a checkbox or a plain text. */
function workedText(column: TableColumn, value: unknown, ctx: Context): string {
  const family = ctx.family(column);
  if (family === "checkbox") return value ? "Yes" : "No";
  if (family === "date") {
    const text = String(value);
    return text.includes("T") ? momentText(text, ctx.zone) : dayText(text);
  }
  return String(value);
}

/** A cell as the people read it. Empty cells read as "". */
export function cellText(column: TableColumn, value: unknown, ctx: Context): string {
  if (value === null || value === undefined) return "";
  switch (column.kind) {
    case "number":
      return numberText(String(value), column.options);
    case "date":
      return column.options.time ? momentText(String(value), ctx.zone) : dayText(String(value));
    case "created_at":
    case "updated_at":
      return momentText(String(value), ctx.zone);
    case "checkbox":
      return "Yes";
    case "choice":
      return choiceName(column, String(value));
    case "choices":
      return (value as string[]).map((id) => choiceName(column, id)).join(", ");
    case "person":
    case "created_by":
      return ctx.shared ? String(value) : personLabel(ctx.people, String(value));
    case "file":
      if (typeof value === "number") return value === 1 ? "1 file" : `${value} files`;
      return (value as { name: string }[]).map((file) => file.name).join(", ");
    case "link": {
      const link = value as { rows: { name: string }[] } | { names: string[] };
      return ("names" in link ? link.names : link.rows.map((row) => row.name)).join(", ");
    }
    case "lookup":
      return (value as { values: string[] }).values.join(", ");
    case "formula":
    case "rollup":
      return workedText(column, value, ctx);
    default:
      return String(value);
  }
}

/** A group's key as its heading reads it: a choice's or person's name, a linked row's name, a day, a number or a text. */
export function keyText(column: TableColumn, key: unknown, ctx: Context): string {
  if (key === null || key === undefined) return "Empty";
  if (typeof key === "object") return (key as { name: string }).name;
  const family = ctx.family(column);
  if (family === "checkbox") return key ? "Yes" : "No";
  if (column.kind === "choice" || column.kind === "choices") return choiceName(column, String(key));
  if (column.kind === "person" || column.kind === "created_by") return cellText(column, key, ctx);
  if (family === "date") return dayText(String(key));
  return String(key);
}

/** Whether a cell holds nothing. A checkbox holds nothing when it is not ticked. */
export function isEmpty(value: unknown): boolean {
  if (value === null || value === undefined || value === false || value === "") return true;
  if (Array.isArray(value)) return value.length === 0;
  if (value !== null && typeof value === "object" && "total" in value) return value.total === 0;
  return false;
}

/** The text a cell copies. A number and a day copy as they are typed, so that a paste reads them back. */
export function copyText(column: TableColumn, value: unknown, ctx: Context): string {
  if (value === null || value === undefined) return "";
  if (column.kind === "number") return String(value);
  if (column.kind === "date" && !column.options.time) return String(value);
  if (column.kind === "date") return zonedInput(String(value), ctx.zone).replace("T", " ");
  return cellText(column, value, ctx);
}

export type Parsed = { value: unknown } | { error: string };

function findChoice(column: TableColumn, name: string) {
  const choices = (column.options.choices as { id: string; name: string }[] | undefined) ?? [];
  return choices.find((choice) => choice.name.toLowerCase() === name.toLowerCase());
}

/** The value that a pasted text means in a column, or the sentence that says why it cannot be pasted. */
export function parseText(column: TableColumn, text: string, ctx: Context): Parsed {
  const trimmed = text.trim();
  if (trimmed === "") return { value: null };
  switch (column.kind) {
    case "text":
    case "long_text":
    case "url":
    case "email":
    case "phone":
      return { value: trimmed };
    case "number": {
      const bare = trimmed.replace(/[\s,]/g, "").replace(/^[$€£₹]|%$/g, "");
      return /^-?\d+(\.\d+)?$/.test(bare) ? { value: bare } : { error: "Use a number like 12.5." };
    }
    case "checkbox":
      if (/^(yes|true|1|x)$/i.test(trimmed)) return { value: true };
      return /^(no|false|0)$/i.test(trimmed) ? { value: null } : { error: "Use yes or no." };
    case "date":
      if (!column.options.time) {
        if (!/^\d{4}-\d{2}-\d{2}$/.test(trimmed) || Number.isNaN(Date.parse(`${trimmed}T00:00:00Z`))) return { error: "Use a date like 2026-12-31." };
        return { value: trimmed };
      }
      if (!/^\d{4}-\d{2}-\d{2} \d{2}:\d{2}$/.test(trimmed)) return { error: "Use a date and time like 2026-12-31 10:30." };
      return { value: fromZoned(trimmed.replace(" ", "T"), ctx.zone) };
    case "rating":
      return /^[1-5]$/.test(trimmed) ? { value: Number(trimmed) } : { error: "Use a rating from 1 to 5." };
    case "choice": {
      const found = findChoice(column, trimmed);
      return found ? { value: found.id } : { error: `No choice called ${trimmed}.` };
    }
    case "choices": {
      const ids: string[] = [];
      for (const name of trimmed.split(",")) {
        const found = findChoice(column, name.trim());
        if (!found) return { error: `No choice called ${name.trim()}.` };
        ids.push(found.id);
      }
      return { value: ids };
    }
    case "person": {
      const found = ctx.people.find((person) => (person.name ?? "").toLowerCase() === trimmed.toLowerCase());
      return found ? { value: found.user_id } : { error: `No team member called ${trimmed}.` };
    }
    default:
      return { error: "This column cannot be pasted into." };
  }
}

/** A count with the noun that goes with it: "1 row", "2 rows", "0 rows". */
export const counted = (count: number, one: string, many: string) => `${count} ${count === 1 ? one : many}`;

/** Rows of cells as tab-separated text, one row a line. */
export function toTsv(rows: string[][]): string {
  return rows.map((row) => row.join("\t")).join("\n");
}

export function fromTsv(text: string): string[][] {
  return text.replace(/\r?\n$/, "").split(/\r?\n/).map((line) => line.split("\t"));
}
