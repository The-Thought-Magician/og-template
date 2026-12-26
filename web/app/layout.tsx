import { Header } from "@/components/header";
import { SessionProvider } from "@/components/session";
import "./globals.css";

export default function RootLayout({ children }: { children: React.ReactNode }) {
  return (
    <html lang="en">
      <body>
        <SessionProvider>
          <Header />
          <main className="mx-auto max-w-2xl px-4 py-8">{children}</main>
        </SessionProvider>
      </body>
    </html>
  );
}
