"use client";

import Link from "next/link";
import { notFound } from "next/navigation";
import { useSession, useSignedIn } from "@/components/session";
import { Page } from "@/components/page";
import { Installed } from "@/components/store/installed";

/** The apps on this machine, with their buttons. Owner only, like the rest of the store. */
export default function InstalledApps() {
  const user = useSignedIn();
  if (!useSession().config.store) notFound();
  return (
    user && (
      <Page
        title="Installed apps"
        wide
        actions={
          <Link href="/store" className="button-quiet">
            Back to the store
          </Link>
        }
      >
        <Installed />
      </Page>
    )
  );
}
