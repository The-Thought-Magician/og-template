"use client";

import Link from "next/link";
import { useBook } from "@/components/tables/use-book";
import { type Crm } from "@/lib/api";
import { PipelineBoard } from "./pipeline-board";

/** The pipeline of a CRM: its book is read here, and the board is drawn from its deals table. */
export function Pipeline({ crm }: { crm: Crm }) {
  const { book, missing, error } = useBook(crm.book_id);
  const deals = book?.tables.find((table) => table.id === crm.roles.deals);
  const failed = missing ? "The book of this CRM is not there." : error;

  return (
    <section aria-labelledby="pipeline-title" className="flex flex-col gap-4">
      <h2 id="pipeline-title">Pipeline</h2>
      {crm.role === "owner" && (
        <p className="text-sm">
          <Link href={`/crm/${crm.id}?show=settings`} className="link">
            Change the chances
          </Link>
        </p>
      )}
      {failed && <p role="alert">{failed}</p>}
      {!book && !failed && <p role="status">Loading</p>}
      {book && !deals && <p role="alert">This CRM has no deals table.</p>}
      {book && deals && <PipelineBoard crm={crm} deals={deals} />}
    </section>
  );
}
