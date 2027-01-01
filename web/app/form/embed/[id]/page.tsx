"use client";

import { notFound } from "next/navigation";
import { Answer } from "@/components/form/answer";
import { useSession } from "@/components/session";
import { useIsClient } from "@/lib/fragment-token";

/** A form app in another site's page: the form alone, with no header and no margin around it. */
export default function Embed() {
  const ready = useIsClient();
  const { config } = useSession();
  if (!config.forms_app) notFound();
  return (
    <>
      <title>{`Form · ${config.app_name}`}</title>
      <div className="p-2">{ready && <Answer />}</div>
    </>
  );
}
