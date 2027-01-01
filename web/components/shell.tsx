"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";
import { useEffect, useId, useState } from "react";
import { BarLink, MenuLink } from "./nav-items";
import { Bell } from "./notices/bell";
import { GoTo } from "./go-to";
import { Icon } from "./icon";
import { useModalDialog } from "./side-panel";
import { navItems, type NavItem } from "@/lib/nav";
import type { Config, User } from "@/lib/api";

/**
 * The frame of an app page. From 1024px a side menu; below it a slim top bar and a bottom bar.
 * The bottom bar's padding below the page keeps the last thing on the page in view.
 */
export function Shell({ config, user, children }: { config: Config; user: User; children: React.ReactNode }) {
  const path = usePathname();
  const [goTo, setGoTo] = useState(false);
  const [more, setMore] = useState(false);
  const { main, foot, notices } = navItems(config, user);
  const all = [...main, ...foot];
  // The page on show is always in the bottom bar: it takes the last place when it is not one of the first four.
  const here = main.findIndex((item) => path === item.href || path.startsWith(`${item.href}/`));
  const bar = here > 3 ? [...main.slice(0, 3), main[here]] : main.slice(0, 4);

  // Ctrl K or Cmd K opens "Go to" on any app page. It waits while another dialog is open, so it never stacks on one.
  useEffect(() => {
    function onKey(event: KeyboardEvent) {
      if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === "k") {
        if (document.querySelector("dialog[open]")) return;
        event.preventDefault();
        setGoTo(true);
      }
    }
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, []);

  return (
    <div className="flex min-h-dvh pb-[calc(3.5rem+env(safe-area-inset-bottom))] lg:pb-0">
      <aside className="sticky top-0 hidden h-dvh w-56 shrink-0 flex-col gap-1 overflow-y-auto border-r border-border bg-surface p-3 lg:flex">
        <Link href="/" className="truncate px-2 py-1 font-medium">
          {config.app_name}
        </Link>
        <button
          type="button"
          onClick={() => setGoTo(true)}
          className="mt-2 flex min-h-9 w-full items-center gap-2 rounded-md border border-border px-2 text-sm text-muted transition-colors duration-150 hover:bg-border/40 motion-reduce:transition-none pointer-coarse:min-h-11"
        >
          <Icon name="search" className="size-4 shrink-0" />
          <span>Go to</span>
          <kbd className="ml-auto font-sans text-xs">Ctrl K</kbd>
        </button>
        <nav aria-label="Main" className="mt-2 flex min-h-0 flex-1 flex-col gap-0.5">
          {main.map((item) => (
            <MenuLink key={item.key} item={item} />
          ))}
          <div className="mt-auto flex flex-col gap-0.5">
            {notices && <Bell className="w-full" />}
            {foot.map((item) => (
              <MenuLink key={item.key} item={item} />
            ))}
          </div>
        </nav>
      </aside>

      <div className="flex min-w-0 flex-1 flex-col">
        <header className="sticky top-0 z-10 flex h-12 items-center justify-between gap-3 border-b border-border bg-surface px-4 lg:hidden">
          <Link href="/" className="min-w-0 truncate font-medium">
            {config.app_name}
          </Link>
          <button type="button" className="icon-button" aria-label="Go to" onClick={() => setGoTo(true)}>
            <Icon name="search" />
          </button>
        </header>
        <main id="main" tabIndex={-1} className="min-w-0 flex-1 focus:outline-none">
          {children}
        </main>
      </div>

      <nav
        aria-label="Quick links"
        className="fixed inset-x-0 bottom-0 z-20 flex h-[calc(3.5rem+env(safe-area-inset-bottom))] items-stretch border-t border-border bg-surface pb-[env(safe-area-inset-bottom)] lg:hidden"
      >
        {bar.map((item) => (
          <BarLink key={item.key} item={item} />
        ))}
        <button
          type="button"
          aria-haspopup="dialog"
          onClick={() => setMore(true)}
          className="flex min-w-0 flex-1 flex-col items-center justify-center gap-0.5 text-[11px] leading-tight text-muted"
        >
          <Icon name="ellipsis" className="size-4 shrink-0" />
          <span>More</span>
        </button>
      </nav>

      {more && <More main={main} foot={foot} notices={notices} onClose={() => setMore(false)} />}
      {goTo && <GoTo items={all} onClose={() => setGoTo(false)} />}
    </div>
  );
}

/** Every page of the person, from the bottom bar's "More". It is a sheet from the bottom of the screen. */
function More({ main, foot, notices, onClose }: { main: NavItem[]; foot: NavItem[]; notices: boolean; onClose: () => void }) {
  const shell = useModalDialog();
  const titleId = useId();
  return (
    <dialog
      ref={shell}
      aria-labelledby={titleId}
      onClose={onClose}
      className="fixed inset-x-0 top-auto bottom-0 m-0 max-h-[80dvh] w-full max-w-none rounded-t-lg border-t border-border bg-surface p-0 pb-[env(safe-area-inset-bottom)] text-foreground"
    >
      <div className="flex items-center justify-between gap-3 px-4 pt-3">
        <h2 id={titleId} className="text-base">
          More
        </h2>
        <button type="button" className="icon-button" aria-label="Close" onClick={() => shell.current?.close()}>
          <Icon name="x" />
        </button>
      </div>
      <nav aria-label="All pages" className="flex flex-col gap-0.5 overflow-y-auto p-2">
        {main.map((item) => (
          <MenuLink key={item.key} item={item} onNavigate={() => shell.current?.close()} />
        ))}
        {notices && <Bell className="w-full" />}
        {foot.map((item) => (
          <MenuLink key={item.key} item={item} onNavigate={() => shell.current?.close()} />
        ))}
      </nav>
    </dialog>
  );
}
