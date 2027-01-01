import { Schibsted_Grotesk } from "next/font/google";
import { Chrome } from "@/components/chrome";
import { Consent, PrivacyLink } from "@/components/consent";
import { Platforms } from "@/components/platforms";
import { SessionProvider } from "@/components/session";
import "./globals.css";

const font = Schibsted_Grotesk({ subsets: ["latin"], variable: "--font-app" });

export default function RootLayout({ children }: { children: React.ReactNode }) {
  return (
    <html lang="en" className={font.variable}>
      <body>
        <SessionProvider>
          {/* The first thing focus reaches: it jumps over the menus to the page. */}
          <a
            href="#main"
            className="sr-only focus:not-sr-only focus:fixed focus:top-2 focus:left-2 focus:z-50 focus:rounded-md focus:border focus:border-border focus:bg-surface focus:px-3 focus:py-2"
          >
            Skip to the page
          </a>
          <Consent />
          <Chrome>{children}</Chrome>
          <PrivacyLink />
          <Platforms />
        </SessionProvider>
      </body>
    </html>
  );
}
