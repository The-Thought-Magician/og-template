"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";
import { Bell } from "./notices/bell";
import { useSession } from "./session";

function NavLink({ href, children }: { href: string; children: React.ReactNode }) {
  const current = usePathname() === href;
  return (
    <Link
      href={href}
      aria-current={current ? "page" : undefined}
      className={`inline-flex min-h-11 items-center underline-offset-4 hover:text-foreground hover:underline ${current ? "text-foreground" : "text-muted"}`}
    >
      {children}
    </Link>
  );
}

export function Header() {
  const { config, user } = useSession();
  return (
    <header className="border-b border-border">
      <div className="mx-auto flex max-w-6xl flex-wrap items-center justify-between gap-x-4 px-4 py-2">
        <Link href="/" className="inline-flex min-h-11 items-center font-medium">
          {config.app_name}
        </Link>
        <nav aria-label="Main" className="flex flex-wrap gap-x-4">
          {user ? (
            <>
              {config.insights && <NavLink href="/insights">Insights</NavLink>}
              {config.files && <NavLink href="/files">Files</NavLink>}
              {config.boards && <NavLink href="/boards">Boards</NavLink>}
              {config.tables && <NavLink href="/tables">Tables</NavLink>}
              {config.forms_app && <NavLink href="/forms">Forms</NavLink>}
              {config.crm && <NavLink href="/crm">CRM</NavLink>}
              {config.money && <NavLink href="/money">Money</NavLink>}
              {config.meetings && <NavLink href="/meetings">Meetings</NavLink>}
              {config.teams && <NavLink href="/teams">Teams</NavLink>}
              {user.assistant && <NavLink href="/assistant">Assistant</NavLink>}
              {config.automations && <Bell />}
              <NavLink href="/account">Account</NavLink>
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
