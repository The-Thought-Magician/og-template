"use client";

import { notFound, useParams, useSearchParams } from "next/navigation";
import Link from "next/link";
import { Suspense, useState } from "react";
import { PresenceProvider } from "@/components/presence";
import { Page } from "@/components/page";
import { SidePanel } from "@/components/side-panel";
import { Tabs } from "@/components/tabs";
import { BookSearch } from "@/components/tables/book-search";
import { AskBook } from "@/components/tables/ask-book";
import { ChangeBook } from "@/components/tables/change-book";
import { RemoveSamples, UndoLast } from "@/components/tables/book-ai";
import { Automations } from "@/components/automations/automations";
import { SaveTemplate } from "@/components/tables/book-template";
import { FormsPanel } from "@/components/tables/forms";
import { PublicNote } from "@/components/tables/view-share";
import { TableChanges } from "@/components/tables/table-tabs";
import { useBook } from "@/components/tables/use-book";
import { ViewMenu } from "@/components/tables/view-menu";
import { ViewShell } from "@/components/tables/view-shell";
import { useSession, useSignedIn } from "@/components/session";
import { bookPlace } from "@/lib/automations";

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
  const [changing, setChanging] = useState(false);
  if (missing) notFound();
  // The table and the view in the address; when they are not there, the first of each is shown.
  const table = book?.tables.find((item) => item.id === params.get("table")) ?? book?.tables[0];
  const view = table?.views.find((item) => item.id === params.get("view")) ?? table?.views[0];
  const member = book ? book.role !== "viewer" : false;

  return (
    <Page
      wide
      title={book ? book.title : "Book"}
      // The table changes are a member's job, so only a member sees the button that opens them.
      actions={
        member &&
        table && (
          <button type="button" className="button-quiet" onClick={() => setChanging(true)}>
            Change the tables
          </button>
        )
      }
      tabs={
        book &&
        table && (
          <Tabs label="Tables" items={book.tables.map((item) => ({ key: item.id, title: item.title, href: `/tables/${book.id}?table=${item.id}` }))} current={table.id} />
        )
      }
    >
      <div className="sticky top-0 z-10 bg-background">
        <p role="status" className="empty:hidden">
          {news}
        </p>
        {error && <p role="alert">{error}</p>}
      </div>
      {book?.archived && <p className="text-muted">This book is archived.</p>}
      {!book && !error && <p role="status">Loading</p>}
      {book && (
        <div className="mt-4 flex flex-col gap-5">
          {!table && <p>This book has no tables.</p>}
          {table && view && (
            <nav aria-label="Views" className="flex flex-wrap gap-1">
              {table.views.map((item) => (
                <Link
                  key={item.id}
                  href={`/tables/${book.id}?table=${table.id}&view=${item.id}`}
                  className="inline-flex min-h-9 items-center rounded-md px-2 text-sm text-muted hover:bg-border/40 hover:text-foreground aria-[current=page]:bg-border/60 aria-[current=page]:font-medium aria-[current=page]:text-foreground pointer-coarse:min-h-11 motion-reduce:transition-none"
                  aria-current={item.id === view.id ? "page" : undefined}
                >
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
      <SidePanel title="Change the tables" open={changing && Boolean(book && table)} onClose={() => setChanging(false)}>
        {book && table && <TableChanges book={book} table={table} act={act} />}
      </SidePanel>
    </Page>
  );
}
