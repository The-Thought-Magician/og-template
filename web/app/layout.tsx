import { Schibsted_Grotesk } from "next/font/google";
import { Header } from "@/components/header";
import { SessionProvider } from "@/components/session";
import "./globals.css";

const font = Schibsted_Grotesk({ subsets: ["latin"], variable: "--font-app" });

export default function RootLayout({ children }: { children: React.ReactNode }) {
  return (
    <html lang="en" className={font.variable}>
      <body>
        <SessionProvider>
          <Header />
          <main>{children}</main>
        </SessionProvider>
      </body>
    </html>
  );
}
