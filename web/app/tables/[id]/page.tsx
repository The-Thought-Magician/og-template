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
import { PublicNote } from "@/components/tables/view-share";
import { Icon } from "@/components/icon";
import { TableChanges } from "@/components/tables/table-tabs";
import { useBook } from "@/components/tables/use-book";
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

/** The panels the page head opens. Each one holds what was below the grid before, so the grid can fill the page. */
type Panel = "search" | "ask" | "change" | "automations" | "tables";

function Detail({ id }: { id: string }) {
  const { config } = useSession();
  const params = useSearchParams();
  const { book, missing, error, news, version, act } = useBook(id);
  const [panel, setPanel] = useState<Panel | null>(null);
  if (missing) notFound();
  // The table and the view in the address; when they are not there, the first of each is shown.
  const table = book?.tables.find((item) => item.id === params.get("table")) ?? book?.tables[0];
  const view = table?.views.find((item) => item.id === params.get("view")) ?? table?.views[0];
  const member = book ? book.role !== "viewer" : false;
  const close = () => setPanel(null);

  return (
    <Page
      wide
      fill
      title={book ? book.title : "Book"}
      // The table changes and the AI changes are a member's job, so only a member sees the buttons that open them.
      actions={
        book && (
          <div className="flex flex-wrap items-center gap-1">
            <button type="button" className="icon-button" aria-label="Search in this book" onClick={() => setPanel("search")}>
              <Icon name="search" />
            </button>
            {config.ai && (
              <button type="button" className="button-quiet" onClick={() => setPanel("ask")}>
                Ask the book
              </button>
            )}
            {config.ai && member && (
              <button type="button" className="button-quiet" onClick={() => setPanel("change")}>
                Change it
              </button>
            )}
            {config.automations && (
              <button type="button" className="button-quiet" onClick={() => setPanel("automations")}>
                Automations
              </button>
            )}
            {member && table && (
              <button type="button" className="button-quiet" onClick={() => setPanel("tables")}>
                Change the tables
              </button>
            )}
          </div>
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
      {book && !table && <p>This book has no tables.</p>}
      {book && table && view && (
        <div className="mt-4 flex min-h-0 flex-1 flex-col gap-4">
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
          <PublicNote table={table} view={view} />
          <ViewShell key={`rows-${view.id}`} book={book} table={table} view={view} act={act} version={version} />
        </div>
      )}
      {book && (
        <>
          <SidePanel title="Search in this book" open={panel === "search"} onClose={close}>
            <BookSearch book={book} />
          </SidePanel>
          {config.ai && (
            <SidePanel title="Ask the book" wide open={panel === "ask"} onClose={close}>
              <AskBook book={book} />
            </SidePanel>
          )}
          {config.ai && member && (
            <SidePanel title="Change it" open={panel === "change"} onClose={close}>
              <div className="flex flex-col gap-6">
                <ChangeBook book={book} act={act} />
                <div className="flex flex-wrap gap-4">
                  <UndoLast book={book} act={act} />
                  <RemoveSamples book={book} act={act} />
                </div>
              </div>
            </SidePanel>
          )}
          {config.automations && (
            <SidePanel title="Automations" wide open={panel === "automations"} onClose={close}>
              <Automations place={bookPlace(book)} />
            </SidePanel>
          )}
        </>
      )}
      <SidePanel title="Change the tables" open={panel === "tables" && Boolean(book && table)} onClose={close}>
        {book && table && <TableChanges book={book} table={table} act={act} />}
      </SidePanel>
    </Page>
  );
}
