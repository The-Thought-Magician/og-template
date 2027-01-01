"use client";

import { useBook } from "@/components/tables/use-book";
import { type Crm } from "@/lib/api";
import { PipelineBoard } from "./pipeline-board";

/**
 * The pipeline of a CRM: its book is read here, and the board is drawn from its deals table.
 * `version` and `onAdd` come from the page, which holds the New deal panel; `added` says the last deal added.
 */
export function Pipeline({ crm, version, added, onAdd }: { crm: Crm; version: number; added: string; onAdd: (stage: string) => void }) {
  const { book, missing, error } = useBook(crm.book_id);
  const deals = book?.tables.find((table) => table.id === crm.roles.deals);
  const failed = missing ? "The book of this CRM is not there." : error;

  return (
    <section aria-labelledby="pipeline-title" className="flex flex-col gap-4">
      {/* The tab already says the name, so the heading is for screen readers only. */}
      <h2 id="pipeline-title" className="sr-only">
        Pipeline
      </h2>
      {added && <p role="status">{added}</p>}
      {failed && <p role="alert">{failed}</p>}
      {!book && !failed && <p role="status">Loading</p>}
      {book && !deals && <p role="alert">This CRM has no deals table.</p>}
      {book && deals && <PipelineBoard crm={crm} deals={deals} people={book.people} version={version} onAdd={onAdd} />}
    </section>
  );
}
