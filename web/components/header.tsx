"use client";

import Link from "next/link";
import { useSession } from "./session";

export function Header() {
  const { config, user } = useSession();
  return (
    <header className="border-b border-border">
      <div className="mx-auto flex max-w-2xl flex-wrap items-center justify-between gap-x-4 px-4 py-2">
        <Link href="/" className="inline-flex min-h-11 items-center font-semibold">
          {config.app_name}
        </Link>
        <nav aria-label="Main" className="flex gap-4">
          {user ? (
            <>
              {config.insights && (
                <Link href="/insights" className="link">
                  Insights
                </Link>
              )}
              <Link href="/account" className="link">
                Account
              </Link>
            </>
          ) : (
            <>
              <Link href="/login" className="link">
                Log in
              </Link>
              <Link href="/signup" className="link">
                Sign up
              </Link>
            </>
          )}
        </nav>
      </div>
    </header>
  );
}
