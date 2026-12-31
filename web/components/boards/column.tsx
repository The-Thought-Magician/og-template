"use client";

import { type PointerEvent as ReactPointerEvent, Fragment, useId, useRef, useState } from "react";
import { api, type Board, type BoardList } from "@/lib/api";
import { cardsOf } from "@/lib/boards";
import { CardItem } from "./card";
import type { Act, Move } from "./use-board";
import type { Drag } from "./use-drag";
import { Talk } from "@/components/talk";

/** A field that adds one thing, and stays focused and open so that several can be typed in a row. */
export function NewTitle({
  label,
  button,
  path,
  done,
  act,
  className,
}: {
  label: string;
  button: string;
  path: string;
  done: string;
  act: Act;
  className: string;
}) {
  const [title, setTitle] = useState("");
  const field = useRef<HTMLInputElement>(null);
  // Whether the field was typed in since the last title was sent.
  const typed = useRef(false);

  return (
    <form
      className={className}
      onSubmit={async (event) => {
        event.preventDefault();
        const text = title;
        typed.current = false;
        setTitle("");
        const worked = await act(() => api("POST", path, { title: text }), done);
        // A title that failed goes back into the field, so that it can be sent again, unless something new was typed meanwhile.
        if (!worked && !typed.current) setTitle(text);
        field.current?.focus();
      }}
    >
      <input
        ref={field}
        className="input"
        required
        maxLength={200}
        placeholder="Title"
        aria-label={label}
        value={title}
        onChange={(event) => {
          typed.current = true;
          setTitle(event.target.value);
        }}
      />
      <Talk />
      <button className="button-quiet self-start">{button}</button>
    </form>
  );
}

/** The place where a dragged card lands: shown in its list, in front of a card or at the end. */
function Gap() {
  return <li className="flex h-14 items-center justify-center rounded-md border-2 border-dashed border-border text-sm text-muted">Drop here</li>;
}

/** The actions of a list: rename it, move it one place left or right, or archive it. */
function ListMenu({ list, lists, index, act, onArchived }: { list: BoardList; lists: BoardList[]; index: number; act: Act; onArchived: () => void }) {
  const [open, setOpen] = useState(false);
  const panel = useId();
  // A list moves in front of the list to its left, or in front of the one after the next (null at the end).
  const left = lists[index - 1]?.id;
  const beyond = lists[index + 2]?.id ?? null;
  const last = index === lists.length - 1;

  return (
    <div>
      <button
        type="button"
        className="button-quiet min-h-8 px-2 py-1 text-sm"
        aria-label={`Actions for ${list.title}`}
        aria-expanded={open}
        aria-controls={panel}
        onClick={() => setOpen(!open)}
      >
        Actions
      </button>
      {open && (
        <div id={panel} className="mt-2 flex flex-col gap-3">
          <Rename list={list} act={act} />
          <button
            type="button"
            className="button-quiet self-start"
            disabled={left === undefined}
            onClick={() => act(() => api("POST", `/api/lists/${list.id}/move`, { before: left }), "Moved the list.")}
          >
            Move left
          </button>
          <button
            type="button"
            className="button-quiet self-start"
            disabled={last}
            onClick={() => act(() => api("POST", `/api/lists/${list.id}/move`, { before: beyond }), "Moved the list.")}
          >
            Move right
          </button>
          <button
            type="button"
            className="button-quiet self-start"
            onClick={async () => {
              if (await act(() => api("POST", `/api/lists/${list.id}`, { archived: true }), "Archived the list. It can be brought back from the Archive view.")) onArchived();
            }}
          >
            Archive the list
          </button>
        </div>
      )}
    </div>
  );
}

function Rename({ list, act }: { list: BoardList; act: Act }) {
  const [name, setName] = useState(list.title);
  return (
    <form
      className="flex flex-col gap-2"
      onSubmit={(event) => {
        event.preventDefault();
        void act(() => api("POST", `/api/lists/${list.id}`, { title: name }), "Renamed the list.");
      }}
    >
      <label className="flex flex-col gap-1">
        Name of the list
        <input className="input" required maxLength={200} value={name} onChange={(event) => setName(event.target.value)} />
        <Talk />
      </label>
      <button className="button-quiet self-start">Save the name</button>
    </form>
  );
}

/** One list: its heading, its cards, the menu and the field to add a card. */
export function Column({
  board,
  whole,
  list,
  lists,
  index,
  act,
  move,
  onOpen,
  filtered,
  drag,
  onStart,
  onArchived,
}: {
  board: Board;
  whole: Board;
  list: BoardList;
  lists: BoardList[];
  index: number;
  act: Act;
  move: Move;
  onOpen: (cardId: string) => void;
  filtered: boolean;
  drag: Drag | null;
  onStart: (event: ReactPointerEvent<HTMLElement>, cardId: string) => void;
  /** Called once the list is archived, when its menu goes with it. */
  onArchived: () => void;
}) {
  const titleId = useId();
  const editable = board.role !== "viewer";
  // The place of the dragged card when it lands in this list: in front of a card, or null for the end.
  const gap = drag?.spot?.listId === list.id ? drag.spot.before : undefined;

  return (
    <section data-list-id={list.id} aria-labelledby={titleId} className="panel flex w-72 shrink-0 flex-col gap-3 sm:w-80">
      <header className="flex items-start justify-between gap-2">
        <h2 id={titleId} className="break-words text-lg font-semibold">
          {list.title}
        </h2>
        {editable && <ListMenu list={list} lists={lists} index={index} act={act} onArchived={onArchived} />}
      </header>
      <ul className="flex flex-col gap-2">
        {cardsOf(board, list.id).map((card) => (
          <Fragment key={card.id}>
            {gap === card.id && <Gap />}
            <CardItem
              board={board}
              whole={whole}
              card={card}
              editable={editable}
              dragging={drag?.cardId === card.id}
              onOpen={() => onOpen(card.id)}
              onMove={(listId, before) => void move(card.id, listId, before)}
              onStart={onStart}
            />
          </Fragment>
        ))}
        {gap === null && <Gap />}
      </ul>
      {editable && (
        <NewTitle
          label={`Title of a new card in ${list.title}`}
          button="Add card"
          path={`/api/lists/${list.id}/cards`}
          done={filtered ? "Added the card. The filter may hide it." : "Added the card."}
          act={act}
          className="flex flex-col gap-2"
        />
      )}
    </section>
  );
}
