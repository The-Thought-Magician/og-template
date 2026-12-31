import Link from "next/link";
import type { Book, TableColumn } from "@/lib/api";

/**
 * The rows a link cell holds, each by its name, and each a link that opens that row in its table with ?row=.
 * The click does not reach the cell, so it does not start an edit.
 */
export function LinkNames({ book, column, value }: { book: Book; column: TableColumn; value: unknown }) {
  const rows = (value as { rows?: { id: string; name: string }[] } | null)?.rows ?? [];
  return (
    <>
      {rows.map((row, index) => (
        <span key={row.id}>
          {index > 0 && ", "}
          <Link href={`/tables/${book.id}?table=${String(column.options.table)}&row=${row.id}`} className="link" onClick={(event) => event.stopPropagation()}>
            {row.name || "Untitled row"}
          </Link>
        </span>
      ))}
    </>
  );
}
