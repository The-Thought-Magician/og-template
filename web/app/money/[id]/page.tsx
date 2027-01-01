"use client";

import { notFound, useParams } from "next/navigation";
import { Suspense } from "react";
import { LedgerPage } from "@/components/money/ledger-page";
import { useSession, useSignedIn } from "@/components/session";

export default function Ledger() {
  const user = useSignedIn();
  if (!useSession().config.money) notFound();
  const { id } = useParams<{ id: string }>();
  return (
    user && (
      <Suspense>
        <LedgerPage key={id} id={id} />
      </Suspense>
    )
  );
}
