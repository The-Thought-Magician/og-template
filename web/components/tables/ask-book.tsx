"use client";

import Link from "next/link";
import { useCallback, useEffect, useState } from "react";
import { Ask } from "@/components/ask";
import { useSession } from "@/components/session";
import { Talk } from "@/components/talk";
import { ChartDraw } from "@/components/tables/chart-view";
import { api, type AskAnswer, type AskTurn, type Book, type BookTable, type TableSummary, type TableView } from "@/lib/api";
import { cellText, contextOf, keyText } from "@/lib/tables";

/** Ask your data: a question about the book, answered by the book's own rows, with how the answer was got. */
export function AskBook({ book }: { book: Book }) {
  const { fail } = useSession();
  const [text, setText] = useState("");
  const [answer, setAnswer] = useState<AskAnswer | null>(null);
  const [turns, setTurns] = useState<AskTurn[]>([]);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  const reload = useCallback(() => api<AskTurn[]>("GET", `/api/books/${book.id}/asks`).then(setTurns), [book.id]);

  useEffect(() => {
    reload().catch((failure) => setError(fail(failure)));
  }, [reload, fail]);

  async function ask() {
    setBusy(true);
    setError("");
    try {
      const zone = Intl.DateTimeFormat().resolvedOptions().timeZone;
      setAnswer(await api<AskAnswer>("POST", `/api/books/${book.id}/ask`, { text, zone }));
      setText("");
      await reload();
    } catch (failure) {
      setError(fail(failure));
    }
    setBusy(false);
  }

  // One question is removed; the others stay.
  async function removeTurn(turn: AskTurn) {
    setBusy(true);
    setError("");
    try {
      await api("DELETE", `/api/books/${book.id}/asks/${turn.id}`);
      await reload();
    } catch (failure) {
      setError(fail(failure));
    }
    setBusy(false);
  }

  async function clear() {
    setBusy(true);
    setError("");
    try {
      await api("DELETE", `/api/books/${book.id}/asks`);
      setAnswer(null);
      await reload();
    } catch (failure) {
      setError(fail(failure));
    }
    setBusy(false);
  }

  return (
    <section aria-labelledby="ask-heading" className="flex flex-col">
      <h2 id="ask-heading" className="text-lg font-medium">
        Ask your data
      </h2>
      <form
        className="mt-3 flex flex-col gap-3"
        onSubmit={(event) => {
          event.preventDefault();
          void ask();
        }}
      >
        <label htmlFor="ask-text">Ask about this book</label>
        <textarea id="ask-text" className="input w-full" rows={2} maxLength={1000} value={text} disabled={busy} onChange={(event) => setText(event.target.value)} />
        <Talk />
        <div>
          <button type="submit" className="button" disabled={busy || text.trim() === ""}>
            Ask
          </button>
        </div>
      </form>
      {error && <p role="alert" className="mt-4">{error}</p>}
      {answer && <Answered book={book} answer={answer} />}
      <div className="mt-6">
        <h3 className="font-medium">Your questions</h3>
        {turns.length === 0 && <p className="mt-2 text-muted">No questions yet.</p>}
        {turns.length > 0 && (
          <ol className="mt-2 flex flex-col gap-3">
            {turns.map((turn) => (
              <li key={turn.id}>
                <p>{turn.question}</p>
                <p className="text-muted">{turn.sentence}</p>
                <div className="mt-1">
                  <Ask
                    label="Delete"
                    name={`Delete the question: ${turn.question}`}
                    question="Delete this question?"
                    yes="Delete it"
                    no="Keep it"
                    disabled={busy}
                    onYes={() => removeTurn(turn)}
                  />
                </div>
              </li>
            ))}
          </ol>
        )}
        {turns.length > 0 && (
          <div className="mt-3">
            <Ask
              label="Clear my questions"
              question="Remove your questions in this book?"
              yes="Remove them"
              no="Keep them"
              disabled={busy}
              onYes={clear}
            />
          </div>
        )}
      </div>
    </section>
  );
}

/** The sentence, the number and the rows or groups of one answer, and how it was got. A book that could not answer gives the sentence only. */
function Answered({ book, answer }: { book: Book; answer: AskAnswer }) {
  const table = book.tables.find((item) => item.id === answer.table);
  return (
    <div className="mt-4 flex flex-col gap-3">
      <p role="status">{answer.sentence}</p>
      {table && (
        <>
          <p className="text-2xl font-medium">{String(answer.number)}</p>
          {answer.groups && (answer.by || answer.split) && <AnswerChart book={book} table={table} answer={answer} summary={answer.groups} />}
          <Result book={book} table={table} answer={answer} />
          <details>
            <summary className="link cursor-pointer">How I got this</summary>
            <ul className="mt-2 list-disc pl-5">
              {answer.how.map((line) => (
                <li key={line}>{line}</li>
              ))}
            </ul>
            <Link className="link mt-2 inline-block" href={`/tables/${book.id}?table=${table.id}&draft=${encodeURIComponent(JSON.stringify(answer.draft))}`}>
              Open it as a view
            </Link>
          </details>
        </>
      )}
    </div>
  );
}

/** The groups of an answer as a bar chart, by the chart parts of the tables. The measure is named as the answer names it. */
function AnswerChart({ book, table, answer, summary }: { book: Book; table: BookTable; answer: AskAnswer; summary: TableSummary }) {
  const view: TableView = {
    id: "answer",
    title: answer.sentence,
    kind: "chart",
    options: { chart: "bar", measure: "count", by: answer.by ?? undefined, split: answer.split ?? undefined },
    shared: null,
  };
  return <ChartDraw table={table} view={view} ctx={contextOf(book, Intl.DateTimeFormat().resolvedOptions().timeZone)} summary={summary} words={answer.labels[0] ?? "Count"} />;
}

/** The rows of the answer, or its groups with their measures, as a table. */
function Result({ book, table, answer }: { book: Book; table: BookTable; answer: AskAnswer }) {
  const ctx = contextOf(book, Intl.DateTimeFormat().resolvedOptions().timeZone);
  const by = table.columns.find((column) => column.id === answer.by);
  const split = table.columns.find((column) => column.id === answer.split);
  const groups = answer.groups;
  const headers = groups
    ? [...(by ? [by.title] : []), ...(split ? [split.title] : []), ...answer.labels]
    : table.columns.map((column) => column.title);
  const lines: string[][] = groups
    ? groups.groups.map((group) => [
        ...(by ? [keyText(by, group.key, ctx)] : []),
        ...(split ? [keyText(split, group.split, ctx)] : []),
        ...group.values.map((value) => String(value ?? "")),
      ])
    : answer.rows.map((row) => table.columns.map((column) => cellText(column, row.cells[column.id], ctx)));
  return (
    <div className="overflow-x-auto">
      <table className="w-full text-left text-sm">
        <thead>
          <tr>
            {headers.map((header, index) => (
              <th key={`${index}-${header}`} scope="col" className="border-b border-border px-2 py-1 font-medium">
                {header}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {lines.map((line, row) => (
            <tr key={row}>
              {line.map((cell, index) => (
                <td key={index} className="border-b border-border px-2 py-1">
                  {cell}
                </td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
