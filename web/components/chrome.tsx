"use client";

import { usePathname } from "next/navigation";

/** The site's header, left out of a form framed in another site: the frame shows the form alone. */
export function SiteHeader({ children }: { children: React.ReactNode }) {
  return usePathname().startsWith("/form/embed/") ? null : children;
}
