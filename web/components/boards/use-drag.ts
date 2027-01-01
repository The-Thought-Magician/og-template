"use client";

import { type PointerEvent as ReactPointerEvent, type RefObject, useCallback, useEffect, useRef, useState } from "react";
import { type Area, dropAt, type Spot } from "./drop";

// A mouse moves this far before a drag starts. A finger may move this far, and no more, during its hold.
const SLOP = 5;
// A finger holds still this long before a drag starts, so that swiping still scrolls.
const HOLD = 300;
// Within EDGE pixels of the left or right edge of the lists, they scroll STEP pixels every FRAME ms.
const EDGE = 48;
const STEP = 12;
const FRAME = 16;
// The click after a drag is swallowed for this long: on a touch screen it can come later than the next turn.
const SWALLOW = 100;
// The panel with the dragged card's title sits this far right of and below the pointer.
const OFFSET = 12;
// Controls inside a card keep their own pointer, and so does its Move control and form.
const CONTROLS = "input, select, textarea, [data-no-drag]";

export type Drag = { cardId: string; spot: Spot | null };

/** The lists and their cards on the page, read from their boxes. */
function areasIn(root: HTMLElement): Area[] {
  return [...root.querySelectorAll<HTMLElement>("[data-list-id]")].map((list) => ({
    id: list.dataset.listId as string,
    box: list.getBoundingClientRect(),
    cards: [...list.querySelectorAll<HTMLElement>("[data-card-id]")].map((card) => ({
      id: card.dataset.cardId as string,
      box: card.getBoundingClientRect(),
    })),
  }));
}

function same(a: Spot | null, b: Spot | null) {
  return a?.listId === b?.listId && a?.before === b?.before;
}

// The click that follows the pointer going up after a drag must not open the card. It is the only click
// that can follow, so the listener goes away after SWALLOW ms, or after that click.
function swallowClick() {
  const stop = (event: MouseEvent) => {
    event.preventDefault();
    event.stopPropagation();
  };
  // The window is kept here, since a test page can be gone before the timer ends.
  const page = window;
  page.addEventListener("click", stop, { capture: true, once: true });
  page.setTimeout(() => page.removeEventListener("click", stop, { capture: true }), SWALLOW);
}

/**
 * Drags a card with the pointer. A mouse drag starts after SLOP pixels, so a click still opens the card.
 * A finger drag starts after HOLD ms without moving. Once it starts, the page does not scroll under it.
 * Escape, a cancelled pointer and a drop outside every list end it without a drop.
 * The returned `ghost` is the panel that shows the dragged card's title near the pointer.
 */
export function useDrag(area: RefObject<HTMLElement | null>, enabled: boolean, onDrop: (cardId: string, spot: Spot) => void) {
  const [drag, setDrag] = useState<Drag | null>(null);
  const ghost = useRef<HTMLDivElement>(null);
  // Ends the press or drag in progress. Each press replaces it, and unmounting calls it.
  const ending = useRef<() => void>(() => {});
  // A card is dragged: a touch on the lists must not scroll the page under it.
  const dragging = useRef(false);
  // A finger is down on a card, or dragging one: the browser's menu must not open, since it cancels the pointer.
  const held = useRef(false);
  const dropped = useRef(onDrop);
  const cancel = useCallback(() => ending.current(), []);

  useEffect(() => {
    dropped.current = onDrop;
  });
  useEffect(() => () => ending.current(), []);

  // A touch listener added after the finger is down is ignored by the browser, so these are set up with the lists.
  // The touch one is not passive, so that it can stop the scrolling.
  useEffect(() => {
    const root = area.current!;
    const block = (event: TouchEvent) => {
      if (dragging.current) event.preventDefault();
    };
    const menu = (event: Event) => {
      if (held.current) event.preventDefault();
    };
    root.addEventListener("touchmove", block, { passive: false });
    root.addEventListener("contextmenu", menu);
    return () => {
      root.removeEventListener("touchmove", block);
      root.removeEventListener("contextmenu", menu);
    };
  }, [area]);

  // The closures below are constants, not declarations, so that the checked root keeps its type in them.
  const start = (event: ReactPointerEvent<HTMLElement>, cardId: string) => {
    const root = area.current;
    const target = event.target as HTMLElement;
    if (!enabled || !root || event.button !== 0 || target.closest(CONTROLS)) return;
    ending.current();

    const session = {
      pointer: event.pointerId,
      el: event.currentTarget,
      startX: event.clientX,
      startY: event.clientY,
      x: event.clientX,
      y: event.clientY,
      touch: event.pointerType === "touch",
      dragging: false,
      hold: 0,
      scroll: 0,
    };
    held.current = session.touch;

    // The panel follows the pointer through its style, so that the board is not drawn again for each move.
    const update = () => {
      ghost.current!.style.transform = `translate(${session.x + OFFSET}px, ${session.y + OFFSET}px)`;
      const spot = dropAt(areasIn(root), session.x, session.y, cardId);
      setDrag((current) => (current && same(current.spot, spot) ? current : { cardId, spot }));
    };

    const scroll = () => {
      const box = root.getBoundingClientRect();
      if (session.x < box.left + EDGE) root.scrollLeft -= STEP;
      else if (session.x > box.right - EDGE) root.scrollLeft += STEP;
      update();
    };

    const begin = () => {
      session.dragging = true;
      dragging.current = true;
      // The card keeps the pointer, so the drag goes on even when the pointer leaves the card.
      session.el.setPointerCapture(session.pointer);
      session.scroll = window.setInterval(scroll, FRAME);
      update();
    };

    const end = (landed: Spot | null) => {
      window.removeEventListener("pointermove", move);
      window.removeEventListener("pointerup", released);
      window.removeEventListener("pointercancel", cancelled);
      window.removeEventListener("keydown", escaped);
      window.clearTimeout(session.hold);
      window.clearInterval(session.scroll);
      if (session.dragging) {
        session.dragging = false;
        swallowClick();
        if (landed) dropped.current(cardId, landed);
      }
      dragging.current = false;
      held.current = false;
      setDrag(null);
    };

    const move = (event: PointerEvent) => {
      if (event.pointerId !== session.pointer) return;
      session.x = event.clientX;
      session.y = event.clientY;
      if (session.dragging) {
        update();
        return;
      }
      if (Math.hypot(session.x - session.startX, session.y - session.startY) <= SLOP) return;
      // A finger that moves before its hold is swiping, which scrolls the page.
      if (session.touch) end(null);
      else begin();
    };

    const released = (event: PointerEvent) => {
      if (event.pointerId !== session.pointer) return;
      end(session.dragging ? dropAt(areasIn(root), event.clientX, event.clientY, cardId) : null);
    };

    const cancelled = (event: PointerEvent) => {
      if (event.pointerId === session.pointer) end(null);
    };

    const escaped = (event: KeyboardEvent) => {
      if (event.key === "Escape") end(null);
    };

    window.addEventListener("pointermove", move);
    window.addEventListener("pointerup", released);
    window.addEventListener("pointercancel", cancelled);
    window.addEventListener("keydown", escaped);
    ending.current = () => end(null);
    if (session.touch) session.hold = window.setTimeout(begin, HOLD);
  };

  return { drag, start, cancel, ghost };
}
