import type { Metadata } from "next";

// The stop link is opened from an email only: search engines leave it out, and its address is not sent to other sites.
export const metadata: Metadata = { robots: { index: false, follow: false }, referrer: "no-referrer" };

export default function StopLayout({ children }: { children: React.ReactNode }) {
  return children;
}
