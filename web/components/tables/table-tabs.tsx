"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useId, useState } from "react";
import { Ask } from "@/components/ask";
import { useSession } from "@/components/session";
import { api, type Book, type BookTable } from "@/lib/api";
import type { BookAct } from "./use-book";
import { Talk } from "@/components/talk";

/** The tables of a book as tabs. Members add, rename, move and remove them; a viewer only sees the tabs. */
export function TableTabs({ book, table, act }: { book: Book; table: BookTable; act: BookAct }) {
  const { fail } = useSession();
  const router = useRouter();
  const id = useId();
  const [title, setTitle] = useState("");
  // The name typed for the rename is kept for the table it was typed for: another tab shows its own title.
  const [typed, setTyped] = useState<{ table: string; name: string } | null>(null);
  const name = typed?.table === table.id ? typed.name : table.title;
  const [problem, setProblem] = useState("");
  const member = book.role !== "viewer";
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
    <div className="flex flex-col gap-3">
      <nav aria-label="Tables" className="flex flex-wrap gap-4">
        {book.tables.map((item) => (
          <Link key={item.id} href={`/tables/${book.id}?table=${item.id}`} className="link aria-[current=page]:font-medium aria-[current=page]:text-foreground aria-[current=page]:no-underline" aria-current={item.id === table.id ? "page" : undefined}>
            {item.title}
          </Link>
        ))}
      </nav>
      {problem && <p role="alert">{problem}</p>}
      {member && (
        <details>
          <summary className="link cursor-pointer">Change the tables</summary>
          <div className="mt-3 flex flex-col gap-3">
            <div className="flex flex-wrap items-end gap-4">
              <form
                aria-label={`Rename ${table.title}`}
                className="flex flex-wrap items-end gap-2"
                onSubmit={(event) => {
                  event.preventDefault();
                  void act(() => api("POST", `/api/tables/${table.id}`, { title: name.trim() }), `Renamed the table to ${name.trim()}.`);
                }}
              >
                <label className="flex flex-col gap-1">
                  Table name
                  <input className="input" required maxLength={200} value={name} onChange={(event) => setTyped({ table: table.id, name: event.target.value })} />
                  <Talk />
                </label>
                <button className="button-quiet">Rename the table</button>
              </form>
              <button type="button" className="button-quiet" disabled={at === 0} onClick={() => act(() => api("POST", `/api/tables/${table.id}/move`, { before: book.tables[at - 1].id }), `Moved ${table.title}.`)}>
                Move the table left
              </button>
              <button type="button" className="button-quiet" disabled={at >= book.tables.length - 1} onClick={() => act(() => api("POST", `/api/tables/${table.id}/move`, { before: book.tables[at + 2]?.id ?? null }), `Moved ${table.title}.`)}>
                Move the table right
              </button>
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
            </div>
            <form className="flex flex-wrap items-end gap-2" aria-labelledby={id} onSubmit={add}>
              <h3 id={id} className="w-full text-base">
                New table
              </h3>
              <label className="flex flex-col gap-1">
                Table name
                <input className="input" required maxLength={200} value={title} onChange={(event) => setTitle(event.target.value)} />
                <Talk />
              </label>
              <button className="button-quiet" disabled={title.trim() === ""}>
                Add the table
              </button>
            </form>
          </div>
        </details>
      )}
    </div>
  );
}
