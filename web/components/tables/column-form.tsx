"use client";

import { useId, useState, type FormEvent } from "react";
import { useSession } from "@/components/session";
import { api, type Book, type BoardColour, type BookTable, type TableColumn, type TableKind } from "@/lib/api";
import { COLOURS, colourName } from "@/lib/boards";
import { KIND_NAMES, NAME_KINDS } from "@/lib/tables";
import type { BookAct } from "./use-book";
import { Talk } from "@/components/talk";

type Choice = { id?: string; name: string; colour: BoardColour };
const colours = Object.keys(COLOURS) as BoardColour[];
const COUNTS = [
  ["count", "Rows"],
  ["filled", "Rows with a value"],
  ["sum", "Sum"],
  ["average", "Average"],
  ["min", "Least"],
  ["max", "Greatest"],
] as const;
const SIGNS = [
  ["", "None"],
  ["%", "Percent (%)"],
  ["$", "Dollar ($)"],
  ["€", "Euro (€)"],
  ["£", "Pound (£)"],
  ["₹", "Rupee (₹)"],
] as const;
const FUNCTIONS = "IF, AND, OR, NOT, ROUND, ABS, MIN, MAX, LEN, UPPER, LOWER, TRIM, LEFT, RIGHT, CONTAINS, TODAY, NOW, DATEADD, DATEDIFF, YEAR, MONTH, DAY, BLANK";

/**
 * The name and options of a column, for a new column or a change of an old one. Each kind has the options it
 * takes. A change of kind says how many values would be lost, and asks first.
 */
export function ColumnForm({ book, table, column, act, files, onDone }: { book: Book; table: BookTable; column?: TableColumn; act: BookAct; files: boolean; onDone?: () => void }) {
  const { fail } = useSession();
  const id = useId();
  const zone = Intl.DateTimeFormat().resolvedOptions().timeZone;
  const isName = column !== undefined && column.id === table.columns[0].id;
  const kinds = (Object.keys(KIND_NAMES) as TableKind[]).filter((kind) => (files || kind !== "file") && (!isName || NAME_KINDS.includes(kind)));
  const links = table.columns.filter((item) => item.kind === "link");
  const [title, setTitle] = useState(column?.title ?? "");
  const [kind, setKind] = useState<TableKind>(column?.kind ?? "text");
  const [decimals, setDecimals] = useState(String(column?.options.decimals ?? 0));
  const [sign, setSign] = useState(String(column?.options.sign ?? ""));
  const [time, setTime] = useState(column?.options.time === true);
  const [choices, setChoices] = useState<Choice[]>((column?.options.choices as Choice[] | undefined) ?? []);
  const [linked, setLinked] = useState(String(column?.options.table ?? book.tables.find((item) => item.id !== table.id)?.id ?? table.id));
  const [formula, setFormula] = useState(String(column?.options.formula ?? ""));
  const [link, setLink] = useState(String(column?.options.link ?? links[0]?.id ?? ""));
  const [count, setCount] = useState(String(column?.options.count ?? "count"));
  const [target, setTarget] = useState(String(column?.options.column ?? ""));
  const [problem, setProblem] = useState("");
  const [lost, setLost] = useState<number | null>(null);

  // The columns a lookup or rollup can read: those of the table the chosen link column leads to.
  const reading = book.tables.find((item) => item.id === table.columns.find((found) => found.id === link)?.options.table)?.columns ?? [];

  function options(): Record<string, unknown> {
    switch (kind) {
      case "number":
        return { decimals: Number(decimals), sign };
      case "date":
        return { time };
      case "choice":
      case "choices":
        return { choices: choices.map((choice) => ({ ...(choice.id ? { id: choice.id } : {}), name: choice.name.trim(), colour: choice.colour })) };
      case "link":
        return { table: linked };
      case "formula":
        return { formula };
      case "lookup":
        return { link, column: target };
      case "rollup":
        return count === "count" ? { link, count } : { link, count, column: target };
      default:
        return {};
    }
  }

  // A change to a column is counted first: a new kind, or a removed choice, can lose values, and the person says so before it is saved.
  async function save(event: FormEvent) {
    event.preventDefault();
    setProblem("");
    if (column) {
      try {
        const counted = await api<{ lost: number }>("POST", `/api/columns/${column.id}?dry=true`, { kind, options: options(), zone });
        if (counted.lost > 0) {
          setLost(counted.lost);
          return;
        }
      } catch (failure) {
        setProblem(fail(failure));
        return;
      }
    }
    await apply();
  }

  async function apply() {
    setLost(null);
    const body = { title: title.trim(), kind, options: options(), zone };
    try {
      if (column) await api("POST", `/api/columns/${column.id}`, body);
      else await api("POST", `/api/tables/${table.id}/columns`, body);
    } catch (failure) {
      setProblem(fail(failure));
      return;
    }
    // The book is read again, so that the table shows the change.
    await act(async () => undefined, column ? `Changed ${title.trim()}.` : `Added the column ${title.trim()}.`);
    if (!column) {
      setTitle("");
      setFormula("");
      setChoices([]);
    }
    onDone?.();
  }

  return (
    <form aria-labelledby={id} className="flex flex-col gap-3" onSubmit={save}>
      <h3 id={id} className="text-base">
        {column ? `Change ${column.title}` : "New column"}
      </h3>
      <label className="flex flex-col gap-1">
        Name
        <input className="input" required maxLength={200} value={title} onChange={(event) => setTitle(event.target.value)} />
        <Talk />
      </label>
      <label className="flex flex-col gap-1">
        Kind
        <select className="input" value={kind} onChange={(event) => setKind(event.target.value as TableKind)}>
          {kinds.map((item) => (
            <option key={item} value={item}>
              {KIND_NAMES[item]}
            </option>
          ))}
        </select>
      </label>
      {kind === "number" && (
        <>
          <label className="flex flex-col gap-1">
            Decimal places
            <select className="input" value={decimals} onChange={(event) => setDecimals(event.target.value)}>
              {[0, 1, 2, 3, 4, 5, 6].map((digits) => (
                <option key={digits} value={digits}>
                  {digits}
                </option>
              ))}
            </select>
          </label>
          <label className="flex flex-col gap-1">
            Sign
            <select className="input" value={sign} onChange={(event) => setSign(event.target.value)}>
              {SIGNS.map(([value, words]) => (
                <option key={value} value={value}>
                  {words}
                </option>
              ))}
            </select>
          </label>
        </>
      )}
      {kind === "date" && (
        <label className="flex items-center gap-2">
          <input type="checkbox" className="size-5 accent-accent" checked={time} onChange={(event) => setTime(event.target.checked)} />
          Include a time
        </label>
      )}
      {(kind === "choice" || kind === "choices") && (
        <fieldset className="flex flex-col gap-2">
          <legend className="text-sm">Choices</legend>
          {choices.map((choice, index) => (
            <div key={choice.id ?? index} className="flex flex-wrap items-center gap-2">
              <input aria-label={`Choice ${index + 1} name`} className="input w-40" value={choice.name} onChange={(event) => setChoices(choices.map((item, at) => (at === index ? { ...item, name: event.target.value } : item)))} />
              <Talk />
              <select aria-label={`Choice ${index + 1} colour`} className="input w-32" value={choice.colour} onChange={(event) => setChoices(choices.map((item, at) => (at === index ? { ...item, colour: event.target.value as BoardColour } : item)))}>
                {colours.map((item) => (
                  <option key={item} value={item}>
                    {colourName(item)}
                  </option>
                ))}
              </select>
              <button type="button" className="button-quiet" onClick={() => setChoices(choices.filter((_, at) => at !== index))}>
                Remove choice {index + 1}
              </button>
            </div>
          ))}
          <button type="button" className="button-quiet self-start" onClick={() => setChoices([...choices, { name: "", colour: "blue" }])}>
            Add a choice
          </button>
        </fieldset>
      )}
      {kind === "link" && (
        <label className="flex flex-col gap-1">
          Table to link
          <select className="input" value={linked} onChange={(event) => setLinked(event.target.value)}>
            {book.tables.map((item) => (
              <option key={item.id} value={item.id}>
                {item.title}
              </option>
            ))}
          </select>
        </label>
      )}
      {kind === "formula" && (
        <div className="flex flex-col gap-1">
          <label className="flex flex-col gap-1">
            Formula
            <textarea aria-describedby={`${id}-help`} aria-invalid={problem ? true : undefined} className="input min-h-20 py-2 font-mono text-sm" value={formula} onChange={(event) => setFormula(event.target.value)} />
            <Talk />
          </label>
          <span id={`${id}-help`} className="text-sm text-muted">
            Columns: {table.columns.map((item) => `{${item.title}}`).join(", ")}. Functions: {FUNCTIONS}.
          </span>
          {problem && (
            <p role="alert" className="fail">
              {problem}
            </p>
          )}
        </div>
      )}
      {(kind === "lookup" || kind === "rollup") && (
        <>
          {links.length === 0 ? (
            <p className="text-sm text-muted">Add a link column first. A {kind} reads the rows it links to.</p>
          ) : (
            <label className="flex flex-col gap-1">
              Link column
              <select className="input" value={link} onChange={(event) => setLink(event.target.value)}>
                {links.map((item) => (
                  <option key={item.id} value={item.id}>
                    {item.title}
                  </option>
                ))}
              </select>
            </label>
          )}
          {kind === "rollup" && (
            <label className="flex flex-col gap-1">
              Count
              <select className="input" value={count} onChange={(event) => setCount(event.target.value)}>
                {COUNTS.map(([value, words]) => (
                  <option key={value} value={value}>
                    {words}
                  </option>
                ))}
              </select>
            </label>
          )}
          {(kind === "lookup" || count !== "count") && (
            <label className="flex flex-col gap-1">
              Column of the linked table
              <select className="input" value={target} onChange={(event) => setTarget(event.target.value)}>
                <option value="">Choose a column</option>
                {reading.map((item) => (
                  <option key={item.id} value={item.id}>
                    {item.title}
                  </option>
                ))}
              </select>
            </label>
          )}
        </>
      )}
      {problem && kind !== "formula" && (
        <p role="alert" className="text-sm">
          {problem}
        </p>
      )}
      {lost !== null && (
        <div role="group" aria-label="Values that would be lost" className="flex flex-col gap-2">
          <p>{lost === 1 ? "1 value would be lost." : `${lost} values would be lost.`} Change it anyway?</p>
          <div className="flex flex-wrap gap-3">
            <button type="button" className="button" onClick={apply}>
              Change it
            </button>
            <button type="button" className="button-quiet" onClick={() => setLost(null)}>
              Keep it
            </button>
          </div>
        </div>
      )}
      <div className="flex flex-wrap gap-3">
        {lost === null && <button className="button self-start">{column ? "Save the changes" : "Add the column"}</button>}
        {onDone && (
          <button type="button" className="button-quiet" onClick={onDone}>
            Close
          </button>
        )}
      </div>
    </form>
  );
}
