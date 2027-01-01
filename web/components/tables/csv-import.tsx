"use client";

import Link from "next/link";
import { type FormEvent, useState } from "react";
import { useSession } from "@/components/session";
import { api, type Book, type BookSummary, type BookTable, type BoardColour, type CsvImported, type CsvInto, type CsvLook, request, type TableColumn, type TableKind, type TeamSummary } from "@/lib/api";
import { COLOURS, colourName } from "@/lib/boards";
import { isWorkedOut, KIND_NAMES } from "@/lib/tables";
import { Talk } from "@/components/talk";

const colours = Object.keys(COLOURS) as BoardColour[];
const NOT_TARGETS: TableKind[] = ["link", "person", "file"];

/** A column a file column can be put into: not a link, person, file or worked-out one. */
export const isTarget = (column: TableColumn) => !NOT_TARGETS.includes(column.kind) && !isWorkedOut(column.kind);

/** Sends a CSV file as the raw body of a request, with its type. */
function send<T>(path: string, file: File): Promise<T> {
  return request("POST", path, new Blob([file], { type: "text/csv" })).then((response) => response.json() as Promise<T>);
}

type Where = "book" | "table" | "existing";

/**
 * Imports a CSV file of the team: the file is read first and its columns are shown with their kinds and three values.
 * The rows go into a new book, a new table of a book, or an existing table with each file column paired to one of its columns.
 */
export function CsvImport({ team, books, onMade }: { team: TeamSummary; books: BookSummary[]; onMade: () => void }) {
  const { fail } = useSession();
  const [file, setFile] = useState<File | null>(null);
  const [look, setLook] = useState<CsvLook | null>(null);
  const [where, setWhere] = useState<Where>("book");
  const [title, setTitle] = useState("");
  const [colour, setColour] = useState<BoardColour>("blue");
  const [bookId, setBookId] = useState("");
  const [book, setBook] = useState<Book | null>(null);
  const [tableId, setTableId] = useState("");
  // The column of the table that each file column (by its title) goes to, or "" for none.
  const [pairs, setPairs] = useState<Record<string, string>>({});
  const [made, setMade] = useState<CsvImported | null>(null);
  const [problem, setProblem] = useState("");
  const [busy, setBusy] = useState(false);
  const active = books.filter((item) => !item.archived);
  const table = book?.tables.find((item) => item.id === tableId);
  const paired = Object.values(pairs).filter((to) => to !== "");
  const named = title.trim() !== "";
  const ready = !!file && !!look && !busy && (where === "book" ? named : where === "table" ? named && bookId !== "" : tableId !== "" && paired.length > 0);

  async function chooseFile(chosen: File | undefined) {
    setLook(null);
    setMade(null);
    setProblem("");
    setFile(chosen ?? null);
    if (!chosen) return;
    setBusy(true);
    try {
      const read = await send<CsvLook>(`/api/teams/${team.id}/import/csv/look`, chosen);
      setLook(read);
      // The columns of a new file are paired again with the table that is chosen.
      setPairs(pairsOf(table, read.columns));
      setTitle(chosen.name.replace(/\.[^.]+$/, "").slice(0, 200));
    } catch (failure) {
      setFile(null);
      setProblem(fail(failure));
    } finally {
      setBusy(false);
    }
  }

  async function chooseBook(id: string) {
    setBookId(id);
    setTableId("");
    setPairs({});
    setBook(null);
    if (!id) return;
    try {
      setBook(await api<Book>("GET", `/api/books/${id}`));
    } catch (failure) {
      setProblem(fail(failure));
    }
  }

  // A file column is paired with the column of the same title, ignoring case, when there is one.
  function pairsOf(chosen: BookTable | undefined, columns: CsvLook["columns"]) {
    const found: Record<string, string> = {};
    for (const column of columns) {
      const same = chosen?.columns.find((item) => isTarget(item) && item.title.toLowerCase() === column.title.toLowerCase());
      found[column.title] = same?.id ?? "";
    }
    return found;
  }

  function chooseTable(id: string, columns: CsvLook["columns"]) {
    setTableId(id);
    setPairs(pairsOf(book?.tables.find((item) => item.id === id), columns));
  }

  async function make(event: FormEvent) {
    event.preventDefault();
    if (!file || !ready) return;
    const into: CsvInto =
      where === "book"
        ? { into: "book", title: title.trim(), colour }
        : where === "table"
          ? { into: "table", book: bookId, title: title.trim() }
          : { into: "existing", table: tableId, columns: Object.entries(pairs).filter(([, to]) => to !== "").map(([from, to]) => ({ from, to })) };
    setBusy(true);
    setProblem("");
    try {
      setMade(await send<CsvImported>(`/api/teams/${team.id}/import/csv?into=${encodeURIComponent(JSON.stringify(into))}`, file));
      onMade();
    } catch (failure) {
      setProblem(fail(failure));
    } finally {
      setBusy(false);
    }
  }

  return (
    <section aria-labelledby="csv-import-heading" className="flex flex-col">
      <h3 id="csv-import-heading" className="text-base">Import a CSV file</h3>
      <form aria-label="Import a CSV file" className="flex max-w-2xl flex-col gap-4" onSubmit={make}>
        <label className="flex flex-col gap-1">
          CSV file
          <input type="file" accept=".csv,text/csv" className="input py-2" disabled={busy} onChange={(event) => void chooseFile(event.target.files?.[0])} />
        </label>
        {look && (
          <>
            <p>
              {look.rows} {look.rows === 1 ? "row" : "rows"}, {look.columns.length} {look.columns.length === 1 ? "column" : "columns"}.
            </p>
            <ul className="flex flex-col gap-2">
              {look.columns.map((column) => (
                <li key={column.title}>
                  <span className="font-medium">{column.title}</span>, {KIND_NAMES[column.kind as TableKind]}:{" "}
                  {column.samples.length > 0 ? column.samples.join(", ") : "no values"}
                </li>
              ))}
            </ul>
            <fieldset className="flex flex-col gap-2">
              <legend className="font-medium">Where the rows go</legend>
              {(
                [
                  ["book", "In a new book"],
                  ["table", "In a new table of a book"],
                  ["existing", "In an existing table"],
                ] as const
              ).map(([value, words]) => (
                <label key={value} className="flex items-center gap-2">
                  <input type="radio" name="where" value={value} className="size-5 accent-accent" checked={where === value} onChange={() => setWhere(value)} />
                  {words}
                </label>
              ))}
            </fieldset>
            {where === "book" && (
              <div className="flex flex-wrap items-end gap-3">
                <label className="flex flex-col gap-1">
                  Book name
                  <input className="input" required maxLength={200} value={title} onChange={(event) => setTitle(event.target.value)} />
                  <Talk />
                </label>
                <label className="flex flex-col gap-1">
                  Colour
                  <select className="input" value={colour} onChange={(event) => setColour(event.target.value as BoardColour)}>
                    {colours.map((name) => (
                      <option key={name} value={name}>
                        {colourName(name)}
                      </option>
                    ))}
                  </select>
                </label>
              </div>
            )}
            {where !== "book" && (
              <label className="flex flex-col gap-1">
                Book
                <select aria-label="Book" className="input w-auto" value={bookId} onChange={(event) => void chooseBook(event.target.value)}>
                  <option value="">Choose a book</option>
                  {active.map((item) => (
                    <option key={item.id} value={item.id}>
                      {item.title}
                    </option>
                  ))}
                </select>
              </label>
            )}
            {where === "table" && (
              <label className="flex flex-col gap-1">
                Table name
                <input className="input" required maxLength={200} value={title} onChange={(event) => setTitle(event.target.value)} />
                <Talk />
              </label>
            )}
            {where === "existing" && book && (
              <>
                <label className="flex flex-col gap-1">
                  Table
                  <select aria-label="Table" className="input w-auto" value={tableId} onChange={(event) => chooseTable(event.target.value, look.columns)}>
                    <option value="">Choose a table</option>
                    {book.tables.map((item) => (
                      <option key={item.id} value={item.id}>
                        {item.title}
                      </option>
                    ))}
                  </select>
                </label>
                {table &&
                  look?.columns.map((column) => (
                    <label key={column.title} className="flex flex-col gap-1">
                      Put {column.title} in
                      <select aria-label={`Put ${column.title} in`} className="input w-auto" value={pairs[column.title]} onChange={(event) => setPairs({ ...pairs, [column.title]: event.target.value })}>
                        <option value="">Leave it out</option>
                        {table.columns.filter(isTarget).map((item) => (
                          <option key={item.id} value={item.id}>
                            {item.title}
                          </option>
                        ))}
                      </select>
                    </label>
                  ))}
              </>
            )}
            <div>
              <button className="button" disabled={!ready}>
                Import the file
              </button>
            </div>
          </>
        )}
        {busy && <p role="status">Working</p>}
        {problem && <p role="alert">{problem}</p>}
      </form>
      {made && (
        <div role="status" className="mt-4 flex max-w-2xl flex-col gap-3">
          <p>
            Made {made.rows} {made.rows === 1 ? "row" : "rows"}.
          </p>
          {Object.keys(made.left_out).length === 0 ? (
            <p>No cell was left out.</p>
          ) : (
            <>
              <p>Cells left out, by column:</p>
              <ul>
                {Object.entries(made.left_out).map(([column, count]) => (
                  <li key={column}>
                    {column}: {count}
                  </li>
                ))}
              </ul>
            </>
          )}
          <Link href={`/tables/${made.book_id}`} className="link self-start">
            Open the book
          </Link>
        </div>
      )}
    </section>
  );
}
