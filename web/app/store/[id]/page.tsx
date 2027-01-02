"use client";

import { notFound, useParams } from "next/navigation";
import { Suspense } from "react";
import { useSession, useSignedIn } from "@/components/session";
import { AppDetail } from "@/components/store/app-detail";

/** One app of the store. The id in the address is the app's slug. */
export default function StoreApp() {
  const user = useSignedIn();
  if (!useSession().config.store) notFound();
  const { id } = useParams<{ id: string }>();
  return (
    user && (
      <Suspense>
        <AppDetail key={id} slug={id} />
      </Suspense>
    )
  );
}
