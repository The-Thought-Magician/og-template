"use client";

import Link from "next/link";
import { notFound, useParams, useRouter, useSearchParams } from "next/navigation";
import { Suspense, useEffect, useMemo, useRef, useState } from "react";
import { Archive } from "@/components/boards/archive";
import { Automations } from "@/components/automations/automations";
import { CalendarView } from "@/components/boards/calendar";
import { CardDialog } from "@/components/boards/card-dialog";
import { empty, type Filter, FilterBar, isSet, matches } from "@/components/boards/filter";
import { Lists } from "@/components/boards/lists";
import { Rules } from "@/components/boards/rules";
import { Settings } from "@/components/boards/settings";
import { Swatch } from "@/components/boards/swatch";
import { TableView } from "@/components/boards/table";
import { useBoard } from "@/components/boards/use-board";
import { Here, PresenceProvider, usePresence } from "@/components/presence";
import { useSession, useSignedIn } from "@/components/session";
import type { Board } from "@/lib/api";
import { boardPlace } from "@/lib/automations";
import { boardWords } from "@/lib/presence";

const views = ["lists", "table", "calendar", "rules", "automations", "archive", "settings"] as const;
type View = (typeof views)[number];
const names: Record<View, string> = { lists: "Lists", table: "Table", calendar: "Calendar", rules: "Rules", automations: "Automations", archive: "Archive", settings: "Settings" };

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
        <PresenceProvider scope={id}>
          <Detail key={id} id={id} />
        </PresenceProvider>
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
  // The automations are shown only while they are on; with them off, the view is not offered.
  const offered = views.filter((name) => name !== "automations" || config.automations);
  const view = offered.find((name) => name === requested) ?? "lists";
  const filtering = view === "lists" || view === "table" || view === "calendar";
  // The views show only the cards the filter keeps; the card dialog and the Move form get the whole board.
  const shown = useMemo(() => board && keep(board, filter), [board, filter]);
  // The card that this page opened with a new history entry. Closing that card goes Back, so no entry is left behind.
  const pushed = useRef<string | null>(null);
  const { place } = usePresence();
  // Where this person is on the board: the card that is open, if one is.
  useEffect(() => {
    place({ kind: "board", id, card: cardId ?? undefined });
    return () => place(null);
  }, [place, id, cardId]);

  if (missing) notFound();

  // The other parts of the address, such as the view, stay when a card opens or closes.
  function address(query: URLSearchParams) {
    const text = query.toString();
    return text ? `/boards/${id}?${text}` : `/boards/${id}`;
  }

  function open(card: string) {
    const query = new URLSearchParams(params);
    query.set("card", card);
    pushed.current = card;
    router.push(address(query));
  }

  function close() {
    // A card that came from a link has no entry of this page behind it, so closing replaces its entry.
    if (pushed.current === cardId) {
      router.back();
      return;
    }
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
      <h1 tabIndex={-1} className="flex items-center gap-3">
        {board && <Swatch colour={board.colour} large />}
        {board ? board.title : "Board"}
      </h1>
      {board?.archived && <p className="mt-2 text-muted">This board is archived.</p>}
      {board?.template && <p className="mt-2 text-muted">This board is a template. New boards can start from it.</p>}
      <div className="mt-4 flex flex-col gap-4">
        {board && <Here words={(person) => boardWords(person, Object.fromEntries(board.cards.map((card) => [card.id, card.title])))} />}
        <nav aria-label="Views" className="flex flex-wrap gap-4">
          {offered.map((name) => (
            <Link key={name} href={name === "lists" ? `/boards/${id}` : `/boards/${id}?view=${name}`} className="link aria-[current=page]:font-medium aria-[current=page]:text-foreground aria-[current=page]:no-underline" aria-current={view === name ? "page" : undefined}>
              {names[name]}
            </Link>
          ))}
        </nav>
        {board && filtering && <FilterBar board={board} filter={filter} onChange={setFilter} />}
        {!board && !error && <p>Loading</p>}
        {board && shown && view === "lists" && <Lists board={shown} whole={board} act={act} move={move} onOpen={open} filtered={isSet(filter)} />}
        {board && shown && view === "table" && <TableView board={shown} onOpen={open} />}
        {board && shown && view === "calendar" && <CalendarView board={shown} onOpen={open} />}
        {board && view === "rules" && <Rules board={board} version={version} act={act} />}
        {board && view === "automations" && <Automations place={boardPlace(board)} />}
        {board && view === "archive" && <Archive board={board} version={version} act={act} onOpen={open} />}
        {board && view === "settings" && <Settings board={board} act={act} />}
      </div>
      {board && cardId && <CardDialog board={board} cardId={cardId} version={version} act={act} move={move} onClose={close} />}
    </div>
  );
}
