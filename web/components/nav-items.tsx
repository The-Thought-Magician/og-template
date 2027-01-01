"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";
import { Icon } from "./icon";
import { isCurrent, type NavItem } from "@/lib/nav";

/** A row in the side menu or the sheet. The current page gets a soft background and the accent icon. */
export function MenuLink({ item, onNavigate }: { item: NavItem; onNavigate?: () => void }) {
  const current = isCurrent(usePathname(), item.href);
  return (
    <Link
      href={item.href}
      aria-current={current ? "page" : undefined}
      onClick={onNavigate}
      className={`flex min-h-8 items-center gap-2 rounded-md px-2 text-sm transition-colors duration-150 hover:bg-border/40 motion-reduce:transition-none pointer-coarse:min-h-11 ${current ? "bg-border/60 font-medium" : ""}`}
    >
      <Icon name={item.icon} className={`size-4 shrink-0 ${current ? "text-accent" : "text-muted"}`} />
      <span className="min-w-0 truncate">{item.title}</span>
    </Link>
  );
}

/** One of the first four pages in the bottom bar: the icon with its name under it, 11px. */
export function BarLink({ item }: { item: NavItem }) {
  const current = isCurrent(usePathname(), item.href);
  return (
    <Link
      href={item.href}
      aria-current={current ? "page" : undefined}
      className={`flex min-w-0 flex-1 flex-col items-center justify-center gap-0.5 text-[11px] leading-tight ${current ? "font-medium text-foreground" : "text-muted"}`}
    >
      <Icon name={item.icon} className={`size-4 shrink-0 ${current ? "text-accent" : ""}`} />
      <span className="max-w-full truncate">{item.title}</span>
    </Link>
  );
}
