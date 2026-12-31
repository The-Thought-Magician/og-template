"use client";

import Link from "next/link";
import { useState } from "react";
import { useSession } from "@/components/session";
import { api, type Book, type SearchHit } from "@/lib/api";
import { Talk } from "@/components/talk";

/** Finds the text in every table of the book. Each hit opens its row. */
export function BookSearch({ book }: { book: Book }) {
  const { fail } = useSession();
  const [text, setText] = useState("");
  const [hits, setHits] = useState<SearchHit[] | null>(null);
  const [problem, setProblem] = useState("");

  async function search(event: React.FormEvent) {
    event.preventDefault();
    try {
      setHits(await api<SearchHit[]>("POST", `/api/books/${book.id}/search`, { search: text }));
      setProblem("");
    } catch (failure) {
      setProblem(fail(failure));
    }
  }

  return (
    <section aria-label="Search in this book" className="flex flex-col gap-3">
      <form className="flex flex-wrap items-end gap-3" onSubmit={search}>
        <label className="flex flex-1 flex-col gap-1">
          Search in this book
          <input type="search" className="input" value={text} onChange={(event) => setText(event.target.value)} />
          <Talk />
        </label>
        <button className="button-quiet">Search</button>
      </form>
      {problem && <p role="alert">{problem}</p>}
      {hits?.length === 0 && <p>No rows found.</p>}
      {hits && hits.length > 0 && (
        <ul className="divide-y divide-border">
          {hits.map((hit) => {
            const table = book.tables.find((item) => item.id === hit.table_id);
            return (
              <li key={`${hit.row_id}/${hit.column_id}`} className="py-2">
                <Link href={`/tables/${book.id}?table=${hit.table_id}&row=${hit.row_id}`} className="link">
                  {hit.name}
                </Link>{" "}
                <span className="text-sm text-muted">
                  in {table?.title}, {hit.text}
                </span>
              </li>
            );
          })}
        </ul>
      )}
    </section>
  );
}
