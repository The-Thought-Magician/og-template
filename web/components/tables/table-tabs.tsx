"use client";

import { useRouter } from "next/navigation";
import { useId, useState } from "react";
import { Ask } from "@/components/ask";
import { useSession } from "@/components/session";
import { api, type Book, type BookTable } from "@/lib/api";
import type { BookAct } from "./use-book";
import { Talk } from "@/components/talk";

/**
 * The changes to a book's tables: rename, move, remove and add. They open in a panel from the page's head, so the
 * tables themselves stay on the tabs. Only members reach this panel.
 */
export function TableChanges({ book, table, act }: { book: Book; table: BookTable; act: BookAct }) {
  const { fail } = useSession();
  const router = useRouter();
  const id = useId();
  const [title, setTitle] = useState("");
  // The name typed for the rename is kept for the table it was typed for: another tab shows its own title.
  const [typed, setTyped] = useState<{ table: string; name: string } | null>(null);
  const name = typed?.table === table.id ? typed.name : table.title;
  const [problem, setProblem] = useState("");
  const at = book.tables.findIndex((item) => item.id === table.id);

  async function add(event: React.FormEvent) {
    event.preventDefault();
    try {
      const made = await api<{ id: string; title: string }>("POST", `/api/books/${book.id}/tables`, { title: title.trim() });
      setTitle("");
      router.push(`/tables/${book.id}?table=${made.id}`);
    } catch (failure) {
      setProblem(fail(failure));
    }
  }

  return (
    <div className="flex flex-col gap-6">
      {problem && <p role="alert">{problem}</p>}
      <section className="flex flex-col gap-3" aria-label={`Change ${table.title}`}>
        <form
          aria-label={`Rename ${table.title}`}
          className="field"
          onSubmit={(event) => {
            event.preventDefault();
            void act(() => api("POST", `/api/tables/${table.id}`, { title: name.trim() }), `Renamed the table to ${name.trim()}.`);
          }}
        >
          <label className="field">
            Table name
            <input className="input" required maxLength={200} value={name} onChange={(event) => setTyped({ table: table.id, name: event.target.value })} />
            <Talk />
          </label>
          <button className="button-quiet self-start">Rename the table</button>
        </form>
        <div className="flex flex-wrap gap-2">
          <button type="button" className="button-quiet" disabled={at === 0} onClick={() => act(() => api("POST", `/api/tables/${table.id}/move`, { before: book.tables[at - 1].id }), `Moved ${table.title}.`)}>
            Move the table left
          </button>
          <button type="button" className="button-quiet" disabled={at >= book.tables.length - 1} onClick={() => act(() => api("POST", `/api/tables/${table.id}/move`, { before: book.tables[at + 2]?.id ?? null }), `Moved ${table.title}.`)}>
            Move the table right
          </button>
        </div>
        {book.tables.length > 1 && (
          <Ask
            label="Remove this table"
            question={`Remove ${table.title}? Its rows are lost, and so are the links to it.`}
            yes="Remove the table"
            no="Keep it"
            disabled={false}
            onYes={() => act(() => api("DELETE", `/api/tables/${table.id}`), `Removed ${table.title}.`).then((worked) => worked && router.replace(`/tables/${book.id}`))}
          />
        )}
      </section>
      <form className="field" aria-labelledby={id} onSubmit={add}>
        <h3 id={id} className="text-base">
          New table
        </h3>
        <label className="field">
          Table name
          <input className="input" required maxLength={200} value={title} onChange={(event) => setTitle(event.target.value)} />
          <Talk />
        </label>
        <button className="button self-start" disabled={title.trim() === ""}>
          Add the table
        </button>
      </form>
    </div>
  );
}
