"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";
import { Bell } from "./notices/bell";
import { useSession } from "./session";
import { isCurrent, navItems } from "@/lib/nav";

function NavLink({ href, children }: { href: string; children: React.ReactNode }) {
  const current = isCurrent(usePathname(), href);
  return (
    <Link
      href={href}
      aria-current={current ? "page" : undefined}
      className={`inline-flex min-h-9 items-center text-sm underline-offset-4 hover:text-foreground hover:underline pointer-coarse:min-h-11 ${current ? "font-medium text-foreground" : "text-muted"}`}
    >
      {children}
    </Link>
  );
}

/** The top header, for signed out visitors and the public pages. Its links are the same as the side menu's. */
export function Header() {
  const { config, user } = useSession();
  const menu = user ? navItems(config, user) : null;
  return (
    <header className="border-b border-border">
      <div className="mx-auto flex max-w-6xl flex-wrap items-center justify-between gap-x-4 px-4 py-1">
        <Link href="/" className="inline-flex min-h-9 items-center font-medium pointer-coarse:min-h-11">
          {config.app_name}
        </Link>
        <nav aria-label="Main" className="flex flex-wrap gap-x-4 gap-y-1">
          {menu ? (
            <>
              {menu.main.map((item) => (
                <NavLink key={item.key} href={item.href}>
                  {item.title}
                </NavLink>
              ))}
              {menu.notices && <Bell />}
              {menu.foot.map((item) => (
                <NavLink key={item.key} href={item.href}>
                  {item.title}
                </NavLink>
              ))}
            </>
          ) : (
            <>
              <NavLink href="/login">Log in</NavLink>
              <NavLink href="/signup">Sign up</NavLink>
            </>
          )}
        </nav>
      </div>
    </header>
  );
}
