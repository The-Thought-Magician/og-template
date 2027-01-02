"use client";

import Link from "next/link";
import { notFound } from "next/navigation";
import { useSession, useSignedIn } from "@/components/session";
import { Page } from "@/components/page";
import { Catalogue } from "@/components/store/catalogue";

/** The app store. Its page does not exist for anyone but the owner, and not while the store is off. */
export default function Store() {
  const user = useSignedIn();
  if (!useSession().config.store) notFound();
  return (
    user && (
      <Page
        title="App store"
        wide
        actions={
          <Link href="/store/installed" className="button-quiet">
            Installed apps
          </Link>
        }
      >
        <Catalogue />
      </Page>
    )
  );
}
