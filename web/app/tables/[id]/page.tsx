"use client";

import { notFound, useParams, useSearchParams } from "next/navigation";
import { Suspense } from "react";
import { PresenceProvider } from "@/components/presence";
import { BookSearch } from "@/components/tables/book-search";
import { AskBook } from "@/components/tables/ask-book";
import { ChangeBook } from "@/components/tables/change-book";
import { RemoveSamples, UndoLast } from "@/components/tables/book-ai";
import { Automations } from "@/components/automations/automations";
import { SaveTemplate } from "@/components/tables/book-template";
import { FormsPanel } from "@/components/tables/forms";
import { PublicNote } from "@/components/tables/view-share";
import { TableTabs } from "@/components/tables/table-tabs";
import { useBook } from "@/components/tables/use-book";
import { ViewMenu } from "@/components/tables/view-menu";
import { ViewShell } from "@/components/tables/view-shell";
import { useSession, useSignedIn } from "@/components/session";
import { bookPlace } from "@/lib/automations";
import Link from "next/link";

export default function BookPage() {
  const user = useSignedIn();
  if (!useSession().config.tables) notFound();
  const { id } = useParams<{ id: string }>();
  return (
    user && (
      <Suspense>
        <PresenceProvider scope={id}>
          <Detail key={id} id={id} />
        </PresenceProvider>
      </Suspense>
    )
  );
}

function Detail({ id }: { id: string }) {
  const { config } = useSession();
  const params = useSearchParams();
  const { book, missing, error, news, version, act } = useBook(id);
  if (missing) notFound();
  // The table and the view in the address; when they are not there, the first of each is shown.
  const table = book?.tables.find((item) => item.id === params.get("table")) ?? book?.tables[0];
  const view = table?.views.find((item) => item.id === params.get("view")) ?? table?.views[0];

  return (
    <div className="px-4 py-10">
      <title>{`${book ? book.title : "Book"} · ${config.app_name}`}</title>
      <div className="sticky top-0 z-10 bg-background">
        <p role="status" className="mt-4 empty:hidden">
          {news}
        </p>
        {error && (
          <p role="alert" className="mt-4">
            {error}
          </p>
        )}
      </div>
      <h1 tabIndex={-1}>{book ? book.title : "Book"}</h1>
      {book?.archived && <p className="mt-2 text-muted">This book is archived.</p>}
      {!book && !error && <p role="status">Loading</p>}
      {book && (
        <div className="mt-4 flex flex-col gap-6">
          {!table && <p>This book has no tables.</p>}
          {table && <TableTabs book={book} table={table} act={act} />}
          {table && view && (
            <nav aria-label="Views" className="flex flex-wrap gap-4">
              {table.views.map((item) => (
                <Link key={item.id} href={`/tables/${book.id}?table=${table.id}&view=${item.id}`} className="link aria-[current=page]:font-medium aria-[current=page]:text-foreground aria-[current=page]:no-underline" aria-current={item.id === view.id ? "page" : undefined}>
                  {item.title}
                </Link>
              ))}
            </nav>
          )}
          {table && view && <PublicNote table={table} view={view} />}
          {table && view && <ViewMenu key={`menu-${view.id}`} book={book} table={table} view={view} act={act} />}
          {table && view && <ViewShell key={`rows-${view.id}`} book={book} table={table} view={view} act={act} version={version} />}
          {config.ai && <AskBook book={book} />}
          {config.ai && book.role !== "viewer" && <ChangeBook book={book} act={act} />}
          {config.ai && book.role !== "viewer" && (
            <div className="flex flex-wrap gap-4">
              <UndoLast book={book} act={act} />
              <RemoveSamples book={book} act={act} />
            </div>
          )}
          {table && <FormsPanel key={table.id} book={book} table={table} />}
          <Automations place={bookPlace(book)} />
          <BookSearch book={book} />
          {book.role !== "viewer" && <SaveTemplate book={book} act={act} />}
        </div>
      )}
    </div>
  );
}
