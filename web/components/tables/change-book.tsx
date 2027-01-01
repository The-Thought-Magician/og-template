"use client";

import { useState } from "react";
import { Ask } from "@/components/ask";
import { api, type Book, type ChangeOut } from "@/lib/api";
import { type BookAct } from "@/components/tables/use-book";
import { Talk } from "@/components/talk";

/**
 * Change it: a sentence changes the book. Additions are made at once. Removals and changed kinds
 * are listed with their counts first, and run only after a yes.
 */
export function ChangeBook({ book, act }: { book: Book; act: BookAct }) {
  const [text, setText] = useState("");
  const [result, setResult] = useState<ChangeOut | null>(null);
  const [busy, setBusy] = useState(false);

  // The server says what it made in `done`, so the page does not add its own sentence. A plan that
  // is only listed changes nothing, so no sentence says so either.
  async function send(body: { text: string } | { plan: string }) {
    setBusy(true);
    await act(async () => setResult(await api<ChangeOut>("POST", `/api/books/${book.id}/change`, body)));
    setBusy(false);
  }

  return (
    <section aria-labelledby="change-heading" className="flex flex-col">
      <h2 id="change-heading" className="text-lg font-medium">Change it</h2>
      <form
        className="mt-3 flex flex-col gap-3"
        onSubmit={(event) => {
          event.preventDefault();
          void send({ text });
        }}
      >
        <label htmlFor="change-text">What should change?</label>
        <textarea id="change-text" className="input w-full" rows={2} maxLength={2000} value={text} disabled={busy} onChange={(event) => setText(event.target.value)} />
        <Talk />
        <div>
          <button type="submit" className="button" disabled={busy || text.trim() === ""}>
            Change it
          </button>
        </div>
      </form>
      {result?.done && <p role="status" className="mt-4">{result.done}</p>}
      {result && result.left_out.length > 0 && (
        <div className="mt-3">
          <p>These parts were left out:</p>
          <ul className="list-disc pl-5">
            {result.left_out.map((item) => (
              <li key={item}>{item}</li>
            ))}
          </ul>
        </div>
      )}
      {result?.plan && (
        <div className="mt-4 flex flex-col gap-3">
          <p>These would change:</p>
          <ul className="list-disc pl-5">
            {result.remove.map((item) => (
              <li key={item}>{item}</li>
            ))}
          </ul>
          <Ask
            label="Make these changes"
            question="Make these changes now? Removed things cannot be put back."
            yes="Make them"
            no="Keep the book"
            disabled={busy}
            onYes={() => send({ plan: result.plan! })}
          />
        </div>
      )}
    </section>
  );
}
