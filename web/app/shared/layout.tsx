import type { Metadata } from "next";

// A shared board is opened from its link only: search engines leave it out, and its address is not sent to other sites.
export const metadata: Metadata = { robots: { index: false, follow: false }, referrer: "no-referrer" };

export default function SharedLayout({ children }: { children: React.ReactNode }) {
  return children;
}
