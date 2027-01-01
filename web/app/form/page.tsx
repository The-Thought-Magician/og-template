"use client";

import { notFound } from "next/navigation";
import { Answer } from "@/components/form/answer";
import { useSession } from "@/components/session";
import { useIsClient } from "@/lib/fragment-token";

/** A form that people answer without an account. Its token is in the address after #, which is taken out of the address. */
export default function Form() {
  const ready = useIsClient();
  const { config } = useSession();
  if (!config.tables) notFound();
  return (
    <div className="px-4 py-10">
      <title>{`Form · ${config.app_name}`}</title>
      {ready && <Answer />}
    </div>
  );
}
