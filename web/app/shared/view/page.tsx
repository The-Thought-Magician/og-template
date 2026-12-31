"use client";

import { notFound } from "next/navigation";
import { type FormEvent, useCallback, useEffect, useState } from "react";
import { useSession } from "@/components/session";
import { ChartDraw } from "@/components/tables/chart-view";
import { api, ApiError, type BookTable, type SharedColumn, type SharedView, type TableCursor, type TableRow, type TableView } from "@/lib/api";
import { type Context, cellText, columnLookup, familyOf } from "@/lib/tables";
import { useFragmentToken, useIsClient } from "@/lib/fragment-token";

const GONE = "That view does not exist.";
const NO_LINK = "This link does not work. Ask for a new one.";

/** A view shared by its link. Nobody signs in here: the view is read only, with its search and more rows. */
export default function Shared() {
  const ready = useIsClient();
  const { config } = useSession();
  if (!config.tables) notFound();
  return (
    <div className="px-4 py-10">
      <title>{`Shared view · ${config.app_name}`}</title>
      {ready && <Read />}
    </div>
  );
}

type Shown = { view: SharedView; rows: TableRow[]; next: TableCursor | null };

function Read() {
  const token = useFragmentToken();
  const { fail } = useSession();
  const [shown, setShown] = useState<Shown | null>(null);
  const [term, setTerm] = useState("");
  const [typed, setTyped] = useState("");
  const [failure, setFailure] = useState("");
  const [busy, setBusy] = useState(false);

  // The first page, for a search; or the page after a cursor, added to the rows shown.
  const load = useCallback(
    (search: string, after: TableCursor | null) =>
      api<SharedView>("POST", "/api/shared/view", { token, search: search || null, after }).then(
        (answer) => {
          setShown((before) => (after && before ? { view: answer, rows: [...before.rows, ...answer.rows], next: answer.next } : { view: answer, rows: answer.rows, next: answer.next }));
          setFailure("");
        },
        // A search or more rows that fails keeps the rows shown; the first read has none to keep.
        (error: unknown) => setFailure(error instanceof ApiError && error.status === 404 ? GONE : fail(error)),
      ),
    [token, fail],
  );

  useEffect(() => {
    if (token) void load("", null);
  }, [token, load]);

  // A search or more rows, from a press: the page says it is loading until the read is done.
  function more(search: string, after: TableCursor | null) {
    setBusy(true);
    void load(search, after).finally(() => setBusy(false));
  }

  if (!shown) {
    return (
      <>
        <h1>Shared view</h1>
        {failure || !token ? <p role="alert">{failure || NO_LINK}</p> : <p role="status">Loading</p>}
      </>
    );
  }
  const { view, rows, next } = shown;
  return (
    <>
      <h1 tabIndex={-1}>{view.title}</h1>
      {view.kind !== "chart" && (
        <form
          aria-label="Search the rows"
          className="mt-4 flex flex-wrap items-end gap-2"
          onSubmit={(event: FormEvent) => {
            event.preventDefault();
            setTerm(typed);
            more(typed, null);
          }}
        >
          <label className="flex flex-col gap-1">
            Search the rows
            <input type="search" className="input" value={typed} onChange={(event) => setTyped(event.target.value)} />
          </label>
          <button className="button-quiet" disabled={busy}>
            Search
          </button>
        </form>
      )}
      {failure && <p role="alert">{failure}</p>}
      {busy && <p role="status">Loading</p>}
      <div className="mt-6">
        <SharedBody view={view} rows={rows} />
      </div>
      {next && (
        <button type="button" className="button-quiet mt-4" disabled={busy} onClick={() => more(term, next)}>
          Show more rows
        </button>
      )}
    </>
  );
}

const choicesOf = (column: SharedColumn | undefined) => (column?.options.choices as { id: string; name: string }[] | undefined) ?? [];

/** One row as a card: its name, then the other shown cells. */
function Card({ columns, row, ctx }: { columns: SharedColumn[]; row: TableRow; ctx: Context }) {
  const [name, ...others] = columns;
  return (
    <li className="panel flex flex-col gap-2 p-3">
      <p className="font-medium">{name ? cellText(name, row.cells[name.id], ctx) : ""}</p>
      <dl className="flex flex-col gap-1 text-sm">
        {others.map((column) => (
          <div key={column.id} className="flex gap-2">
            <dt className="text-muted">{column.title}</dt>
            <dd>{cellText(column, row.cells[column.id], ctx)}</dd>
          </div>
        ))}
      </dl>
    </li>
  );
}

/** The rows of the view as its kind shows them, read only. A chart shows its summary, when it is public. */
function SharedBody({ view, rows }: { view: SharedView; rows: TableRow[] }) {
  const zone = Intl.DateTimeFormat().resolvedOptions().timeZone;
  const find = (id: string) => view.columns.find((column) => column.id === id);
  // A public column keeps no options, so a rollup never reads another column here.
  const lookup = columnLookup(view.columns);
  const ctx: Context = { zone, people: [], shared: true, family: (column) => familyOf(column, lookup) };
  const table: BookTable = { id: "shared", title: view.title, rows: 0, columns: view.columns, views: [] };
  const tableView: TableView = { id: "shared", title: view.title, kind: view.kind, options: view.options, shared: null };

  if (view.kind === "chart") {
    return view.summary ? <ChartDraw table={table} view={tableView} ctx={ctx} summary={view.summary} /> : <p>The data of this chart is not public.</p>;
  }
  if (rows.length === 0) return <p>No rows.</p>;

  if (view.kind === "grid") {
    return (
      <table className="w-full border-collapse text-left">
        <caption className="sr-only">{view.title}</caption>
        <thead>
          <tr>
            {view.columns.map((column) => (
              <th key={column.id} scope="col" className="border border-border p-2 font-medium">
                {column.title}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {rows.map((row) => (
            <tr key={row.id}>
              {view.columns.map((column) => (
                <td key={column.id} className="border border-border p-2">
                  {cellText(column, row.cells[column.id], ctx)}
                </td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
    );
  }

  if (view.kind === "board") {
    const by = find(String(view.options.by));
    const choices = choicesOf(by);
    const lanes = by
      ? [
          ...choices.map((choice) => ({ label: choice.name, rows: rows.filter((row) => row.cells[by.id] === choice.id) })),
          { label: "No choice", rows: rows.filter((row) => !choices.some((choice) => choice.id === row.cells[by.id])) },
        ]
      : [{ label: "Rows", rows }];
    return (
      <div className="grid gap-6 md:grid-cols-3">
        {lanes.map((lane) => (
          <section key={lane.label} aria-label={lane.label} className="flex flex-col gap-3">
            <h2 className="text-base">{`${lane.label} (${lane.rows.length})`}</h2>
            <ul className="flex flex-col gap-3">
              {lane.rows.map((row) => (
                <Card key={row.id} columns={view.columns} row={row} ctx={ctx} />
              ))}
            </ul>
          </section>
        ))}
      </div>
    );
  }

  if (view.kind === "calendar") {
    const date = find(String(view.options.date));
    const dated = date
      ? rows
          .filter((row) => row.cells[date.id] !== null && row.cells[date.id] !== undefined)
          .map((row) => ({ row, label: cellText(date, row.cells[date.id], ctx) }))
          .sort((a, b) => String(a.row.cells[date.id]).localeCompare(String(b.row.cells[date.id])))
      : [];
    const undated = date ? rows.filter((row) => row.cells[date.id] === null || row.cells[date.id] === undefined) : rows;
    return (
      <div className="flex flex-col gap-6">
        <ol className="flex flex-col gap-3">
          {dated.map(({ row, label }) => (
            <li key={row.id} className="flex flex-col gap-2">
              <p className="text-sm text-muted">{label}</p>
              <ul>
                <Card columns={view.columns} row={row} ctx={ctx} />
              </ul>
            </li>
          ))}
        </ol>
        {undated.length > 0 && (
          <section aria-label="No date" className="flex flex-col gap-3">
            <h2 className="text-base">No date</h2>
            <ul className="flex flex-col gap-3">
              {undated.map((row) => (
                <Card key={row.id} columns={view.columns} row={row} ctx={ctx} />
              ))}
            </ul>
          </section>
        )}
      </div>
    );
  }

  return (
    <ul className="grid gap-4 sm:grid-cols-2 lg:grid-cols-3">
      {rows.map((row) => (
        <Card key={row.id} columns={view.columns} row={row} ctx={ctx} />
      ))}
    </ul>
  );
}
