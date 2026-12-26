import type { Metadata } from "next";
import "./globals.css";

export const metadata: Metadata = {
  title: "OG Template",
  description: "Accounts, payments and AI insights in one app.",
};

export default function RootLayout({ children }: { children: React.ReactNode }) {
  return (
    <html lang="en">
      <body>{children}</body>
    </html>
  );
}
