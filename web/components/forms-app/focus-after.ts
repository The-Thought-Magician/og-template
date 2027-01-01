"use client";

import { type RefObject, useEffect, useRef } from "react";

/**
 * After a change that removes the element that had the focus, the focus goes to the first of the named places
 * that is there and not disabled. A place is an element with the matching data-focus value inside `scope`.
 * Call the returned function in the handler that changes the page; the focus moves after the page is drawn.
 */
export function useFocusAfter(scope: RefObject<HTMLElement | null>) {
  const wanted = useRef<string[] | null>(null);

  useEffect(() => {
    const names = wanted.current;
    if (!names) return;
    wanted.current = null;
    for (const name of names) {
      const place = scope.current?.querySelector<HTMLElement>(`[data-focus="${name}"]`);
      if (place && !(place as HTMLButtonElement).disabled) {
        place.focus();
        return;
      }
    }
  });

  return (...names: string[]) => {
    wanted.current = names;
  };
}
