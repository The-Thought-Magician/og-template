"use client";

import { useRouter } from "next/navigation";
import { useId, useState } from "react";
import { Icon } from "./icon";
import { Talk } from "./talk";
import { useModalDialog } from "./side-panel";
import type { NavItem } from "@/lib/nav";

/**
 * The "Go to" dialog, opened with Ctrl K or Cmd K. Type to filter the pages that are on, arrows move,
 * Enter opens, Escape closes. It is mounted only while open, and focus goes back when it closes.
 */
export function GoTo({ items, onClose }: { items: NavItem[]; onClose: () => void }) {
  const router = useRouter();
  const shell = useModalDialog();
  const listId = useId();
  const titleId = useId();
  const [query, setQuery] = useState("");
  const [active, setActive] = useState(0);
  const needle = query.trim().toLowerCase();
  const found = items.filter((item) => item.title.toLowerCase().includes(needle));
  // The highlight can be past the end after the list shrinks, so it is kept in range here.
  const index = Math.min(active, found.length - 1);

  function open(item: NavItem) {
    onClose();
    router.push(item.href);
  }

  function onKeyDown(event: React.KeyboardEvent<HTMLInputElement>) {
    if (event.key === "ArrowDown" || event.key === "ArrowUp") {
      event.preventDefault();
      if (found.length === 0) return;
      const step = event.key === "ArrowDown" ? 1 : -1;
      setActive((index + step + found.length) % found.length);
    }
    if (event.key === "Enter" && found[index]) {
      event.preventDefault();
      open(found[index]);
    }
  }

  return (
    <dialog
      ref={shell}
      aria-labelledby={titleId}
      onClose={onClose}
      className="panel m-auto w-[min(32rem,calc(100%-2rem))] max-w-none p-2"
    >
      <h2 id={titleId} className="sr-only">
        Go to a page
      </h2>
      <input
        type="text"
        role="combobox"
        aria-label="Go to a page"
        aria-autocomplete="list"
        aria-expanded={found.length > 0}
        aria-controls={listId}
        aria-activedescendant={index >= 0 ? `${listId}-${index}` : undefined}
        autoComplete="off"
        placeholder="Go to a page"
        value={query}
        onChange={(event) => {
          setQuery(event.target.value);
          setActive(0);
        }}
        onKeyDown={onKeyDown}
        className="input"
      />
      <Talk />
      <ul id={listId} role="listbox" aria-label="Pages" className="mt-2 max-h-80 overflow-y-auto">
        {found.map((item, i) => (
          <li
            key={item.key}
            id={`${listId}-${i}`}
            role="option"
            aria-selected={i === index}
            onMouseEnter={() => setActive(i)}
            onClick={() => open(item)}
            className={`flex min-h-9 cursor-pointer items-center gap-2 rounded-md px-2 text-sm pointer-coarse:min-h-11 ${i === index ? "bg-border/60" : ""}`}
          >
            <Icon name={item.icon} className="size-4 shrink-0 text-muted" />
            <span className="min-w-0 truncate">{item.title}</span>
          </li>
        ))}
      </ul>
      {found.length === 0 && <p className="px-2 py-2 text-sm text-muted">No page has that name.</p>}
    </dialog>
  );
}
