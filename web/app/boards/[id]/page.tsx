"use client";

import Link from "next/link";
import { notFound, useParams, useRouter, useSearchParams } from "next/navigation";
import { Suspense, useMemo, useState } from "react";
import { Archive } from "@/components/boards/archive";
import { CalendarView } from "@/components/boards/calendar";
import { CardDialog } from "@/components/boards/card-dialog";
import { empty, type Filter, FilterBar, matches } from "@/components/boards/filter";
import { Lists } from "@/components/boards/lists";
import { Settings } from "@/components/boards/settings";
import { TableView } from "@/components/boards/table";
import { useBoard } from "@/components/boards/use-board";
import { useSession, useSignedIn } from "@/components/session";
import type { Board } from "@/lib/api";
import { COLOURS } from "@/lib/boards";

const views = ["lists", "table", "calendar", "archive", "settings"] as const;
type View = (typeof views)[number];
const names: Record<View, string> = { lists: "Lists", table: "Table", calendar: "Calendar", archive: "Archive", settings: "Settings" };

/** The board with only the cards that the filter keeps. */
function keep(board: Board, filter: Filter): Board {
  return { ...board, cards: board.cards.filter((card) => matches(card, filter, new Date())) };
}

export default function BoardPage() {
  const user = useSignedIn();
  if (!useSession().config.boards) notFound();
  const { id } = useParams<{ id: string }>();
  return (
    user && (
      <Suspense>
        <Detail key={id} id={id} />
      </Suspense>
    )
  );
}

function Detail({ id }: { id: string }) {
  const { config } = useSession();
  const router = useRouter();
  const params = useSearchParams();
  const { board, missing, error, news, version, act, move } = useBoard(id);
  // The filter is kept while the view changes, so it is held here and not in the address.
  const [filter, setFilter] = useState<Filter>(empty);
  const cardId = params.get("card");
  const requested = params.get("view");
  const view = views.find((name) => name === requested) ?? "lists";
  const filtering = view === "lists" || view === "table" || view === "calendar";
  // The views show only the cards the filter keeps; the card dialog and the Move form get the whole board.
  const shown = useMemo(() => board && keep(board, filter), [board, filter]);

  if (missing) notFound();

  // The other parts of the address, such as the view, stay when a card opens or closes.
  function address(query: URLSearchParams) {
    const text = query.toString();
    return text ? `/boards/${id}?${text}` : `/boards/${id}`;
  }

  function open(card: string) {
    const query = new URLSearchParams(params);
    query.set("card", card);
    router.push(address(query));
  }

  function close() {
    const query = new URLSearchParams(params);
    query.delete("card");
    router.replace(address(query));
  }

  return (
    <div className="px-4 py-10">
      <title>{`${board ? board.title : "Board"} · ${config.app_name}`}</title>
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
      <h1 className="flex items-center gap-3">
        {board && <span aria-hidden="true" className={`inline-block size-4 shrink-0 rounded-full border border-border ${COLOURS[board.colour]}`} />}
        {board ? board.title : "Board"}
      </h1>
      {board?.archived && <p className="mt-2 text-muted">This board is archived.</p>}
      <div className="mt-4 flex flex-col gap-4">
        <nav aria-label="Views" className="flex flex-wrap gap-4">
          {views.map((name) => (
            <Link key={name} href={name === "lists" ? `/boards/${id}` : `/boards/${id}?view=${name}`} className="link" aria-current={view === name ? "page" : undefined}>
              {names[name]}
            </Link>
          ))}
        </nav>
        {board && filtering && <FilterBar board={board} filter={filter} onChange={setFilter} />}
        {!board && !error && <p>Loading</p>}
        {board && shown && view === "lists" && <Lists board={shown} whole={board} act={act} move={move} onOpen={open} />}
        {board && shown && view === "table" && <TableView board={shown} onOpen={open} />}
        {board && shown && view === "calendar" && <CalendarView board={shown} onOpen={open} />}
        {board && view === "archive" && <Archive board={board} version={version} act={act} onOpen={open} />}
        {board && view === "settings" && <Settings board={board} act={act} />}
      </div>
      {board && cardId && <CardDialog board={board} cardId={cardId} version={version} act={act} move={move} onClose={close} />}
    </div>
  );
}
