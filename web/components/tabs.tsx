"use client";

import Link from "next/link";
import { useEffect, useRef } from "react";

export type TabItem = { key: string; title: string; href: string };

/**
 * One line of page sections. `current` is the key of the section on show, and it gets the accent
 * underline. On a phone the line scrolls sideways rather than wrapping, and it starts with the current section in view.
 */
export function Tabs({ label, items, current }: { label: string; items: TabItem[]; current: string }) {
  const line = useRef<HTMLElement>(null);
  const shown = useRef<HTMLAnchorElement>(null);
  useEffect(() => {
    const nav = line.current!;
    const tab = shown.current;
    if (!tab) return;
    const over = tab.getBoundingClientRect().right - nav.getBoundingClientRect().right;
    if (over > 0) nav.scrollLeft += over + 24;
  }, [current]);
  return (
    <nav ref={line} aria-label={label} className="overflow-x-auto border-b border-border px-4 sm:px-6">
      <ul className="-ml-3 flex w-max min-w-full gap-1">
        {items.map((item) => {
          const on = item.key === current;
          return (
            <li key={item.key}>
              <Link
                ref={on ? shown : undefined}
                href={item.href}
                aria-current={on ? "page" : undefined}
                className={`-mb-px inline-flex min-h-9 items-center border-b-2 px-3 text-sm whitespace-nowrap transition-colors duration-150 motion-reduce:transition-none pointer-coarse:min-h-11 ${on ? "border-accent font-medium text-foreground" : "border-transparent text-muted hover:text-foreground"}`}
              >
                {item.title}
              </Link>
            </li>
          );
        })}
      </ul>
    </nav>
  );
}
