"use client";

import { ViewShell } from "@/components/tables/view-shell";
import { useBook } from "@/components/tables/use-book";
import { type Crm } from "@/lib/api";
import { ContactsImport } from "./contacts-import";
import { Duplicates } from "./duplicates";

/** The People or Companies table of a CRM, in the Tables grid with its search and filters, and each row's own page. */
export function Contacts({ crm, kind }: { crm: Crm; kind: "people" | "companies" }) {
  const { book, missing, error, news, act, version } = useBook(crm.book_id);
  const heading = kind === "people" ? "People" : "Companies";
  const table = book?.tables.find((item) => item.id === crm.roles[kind]);
  const failed = missing ? "The book of this CRM is not there." : error;

  return (
    <section aria-labelledby="contacts-title" className="flex flex-col gap-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <h2 id="contacts-title" className="text-base">
          {heading}
        </h2>
        {book && table && crm.role !== "viewer" && <ContactsImport crm={crm} kind={kind} table={table} act={act} />}
      </div>
      {news && <p role="status">{news}</p>}
      {failed && <p role="alert">{failed}</p>}
      {!book && !failed && <p role="status">Loading</p>}
      {book && !table && <p role="alert">This CRM has no {heading.toLowerCase()} table.</p>}
      {book && table && (
        <>
          <ViewShell book={book} table={table} view={table.views[0]} act={act} version={version} record={(row) => `/crm/${crm.id}/${row}`} />
          <Duplicates crm={crm} kind={kind} book={book} table={table} act={act} version={version} />
        </>
      )}
    </section>
  );
}
