"use client";

import { usePathname } from "next/navigation";
import { Header } from "./header";
import { Shell } from "./shell";
import { useSession } from "./session";

/** The site's header, left out of a form framed in another site: the frame shows the form alone. */
export function SiteHeader({ children }: { children: React.ReactNode }) {
  return usePathname().startsWith("/form/embed/") ? null : children;
}

// Public pages keep the top header even when the person is signed in. The match ends at a slash,
// so `/forms`, an app page, does not count as `/form`. Every `/form/...` page, embedded or not, matches.
const TOP_HEADER = /^\/(blog|privacy|login|signup|forgot|reset|confirm|invite|stop|shared|form)(\/|$)/;

/** Picks the frame of the page: the top header for signed out visitors and the public pages, the side menu for the app pages. */
export function Chrome({ children }: { children: React.ReactNode }) {
  const path = usePathname();
  const { config, user } = useSession();
  if (!user || path === "/" || TOP_HEADER.test(path)) {
    return (
      <>
        <SiteHeader>
          <Header />
        </SiteHeader>
        <main id="main" tabIndex={-1} className="focus:outline-none">
          {children}
        </main>
      </>
    );
  }
  return (
    <Shell config={config} user={user}>
      {children}
    </Shell>
  );
}
