import { Schibsted_Grotesk } from "next/font/google";
import { SiteHeader } from "@/components/chrome";
import { Consent, PrivacyLink } from "@/components/consent";
import { Header } from "@/components/header";
import { Platforms } from "@/components/platforms";
import { SessionProvider } from "@/components/session";
import "./globals.css";

const font = Schibsted_Grotesk({ subsets: ["latin"], variable: "--font-app" });

export default function RootLayout({ children }: { children: React.ReactNode }) {
  return (
    <html lang="en" className={font.variable}>
      <body>
        <SessionProvider>
          <Consent />
          <SiteHeader>
            <Header />
          </SiteHeader>
          <main>{children}</main>
          <PrivacyLink />
          <Platforms />
        </SessionProvider>
      </body>
    </html>
  );
}
