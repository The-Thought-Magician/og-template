"use client";

import Link from "next/link";
import { useRef, useState } from "react";
import { AiLeft } from "@/components/ai-left";
import { useSession } from "@/components/session";
import { request, type DescribeEvent, type TeamSummary } from "@/lib/api";
import { readEvents } from "@/lib/stream";
import { Talk } from "@/components/talk";

export const EXAMPLES = [
  "Track my gym members, their plan and when they pay",
  "Keep a list of clients, their projects and what each one owes",
  "Plan my content: each post, its date and who writes it",
];

type Piece = Exclude<DescribeEvent, { event: "done" }>;

/** What a stream event says in plain words. */
export function sentence(piece: Piece): string {
  switch (piece.event) {
    case "title":
      return `Making the book ${piece.data.title}.`;
    case "table":
      return `Added the table ${piece.data.title}.`;
    case "column":
      return `Added the column ${piece.data.title}.`;
    case "view":
      return `Added the view ${piece.data.title}.`;
    case "form":
      return `Added the form ${piece.data.title}.`;
    case "rows":
      return `Added ${piece.data.count} example ${piece.data.count === 1 ? "row" : "rows"}.`;
  }
}

/**
 * Describe it: a sentence becomes a book, piece by piece as the server sends each piece. Stop keeps
 * what is there. The books list is read again when the stream ends, however it ends.
 */
export function DescribeBook({ team, onMade }: { team: TeamSummary; onMade: () => void }) {
  const { fail } = useSession();
  const [text, setText] = useState("");
  const [lines, setLines] = useState<string[]>([]);
  const [book, setBook] = useState<string | null>(null);
  const [leftOut, setLeftOut] = useState<string[]>([]);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const stopper = useRef<AbortController | null>(null);

  async function describe() {
    const controller = new AbortController();
    stopper.current = controller;
    setBusy(true);
    setError("");
    setLines([]);
    setBook(null);
    setLeftOut([]);
    try {
      const response = await request("POST", `/api/teams/${team.id}/describe`, { text }, controller.signal);
      const finished = (await readEvents(response, (event, data) => {
        const piece = { event, data } as Piece;
        setLines((all) => [...all, sentence(piece)]);
        if (piece.event === "title") setBook(piece.data.id);
      })) as { book: string; left_out: string[] };
      setBook(finished.book);
      setLeftOut(finished.left_out);
      setLines((all) => [...all, "Done."]);
    } catch (failure) {
      if (controller.signal.aborted) setLines((all) => [...all, "Stopped. What was made is kept."]);
      else setError(fail(failure));
    } finally {
      stopper.current = null;
      setBusy(false);
      onMade();
    }
  }

  return (
    <section aria-labelledby="describe-heading" className="flex flex-col">
      <h2 id="describe-heading" className="text-lg font-medium">Describe it</h2>
      <p className="mt-1 text-muted">Say what you want to track. The app makes the tables, columns, views and a few example rows.</p>
      <form
        className="mt-4 flex flex-col gap-3"
        onSubmit={(event) => {
          event.preventDefault();
          void describe();
        }}
      >
        <label htmlFor="describe-text">What do you want to track?</label>
        <textarea
          id="describe-text"
          className="input w-full"
          rows={3}
          maxLength={2000}
          value={text}
          disabled={busy}
          onChange={(event) => setText(event.target.value)}
        />
        <Talk />
        <ul aria-label="Examples" className="flex flex-wrap gap-2">
          {EXAMPLES.map((example) => (
            <li key={example}>
              <button type="button" className="button-quiet text-left" disabled={busy} onClick={() => setText(example)}>
                {example}
              </button>
            </li>
          ))}
        </ul>
        <div className="flex gap-3">
          <button type="submit" className="button" disabled={busy || text.trim() === ""}>
            Describe it
          </button>
          {busy && (
            <button type="button" className="button-quiet" onClick={() => stopper.current?.abort()}>
              Stop
            </button>
          )}
        </div>
      </form>
      <AiLeft team={team.id} />
      {error && (
        <p role="alert" className="mt-4">
          {error}
        </p>
      )}
      {lines.length > 0 && (
        <ul role="status" aria-label="Progress" className="mt-4 list-disc pl-5">
          {lines.map((line, index) => (
            <li key={index}>{line}</li>
          ))}
        </ul>
      )}
      {book && (
        <p className="mt-3">
          <Link href={`/tables/${book}`} className="link">
            Open the book
          </Link>
        </p>
      )}
      {leftOut.length > 0 && (
        <div className="mt-3">
          <p>These parts could not be made:</p>
          <ul className="list-disc pl-5">
            {leftOut.map((item) => (
              <li key={item}>{item}</li>
            ))}
          </ul>
        </div>
      )}
    </section>
  );
}
