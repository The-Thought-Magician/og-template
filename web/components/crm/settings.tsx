"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useState } from "react";
import { Ask } from "@/components/ask";
import { useSession } from "@/components/session";
import { api, type Crm } from "@/lib/api";
import { ChancesSettings } from "./chances-settings";

/** The CRM's book in Tables, the owner's chances, and, for the owner, the removal of the CRM with its book. */
export function CrmSettings({ crm }: { crm: Crm }) {
  const { fail } = useSession();
  const router = useRouter();
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState("");

  async function remove() {
    setBusy(true);
    setProblem("");
    try {
      await api("DELETE", `/api/books/${crm.book_id}`);
      router.push("/crm");
    } catch (failure) {
      setProblem(fail(failure));
      setBusy(false);
    }
  }

  return (
    <section aria-labelledby="settings-title" className="flex max-w-xl flex-col gap-4">
      <h2 id="settings-title" className="text-base">
        Settings
      </h2>
      <p className="text-sm">
        The people, companies and deals are rows of the book in{" "}
        <Link href={`/tables/${crm.book_id}`} className="link">
          Tables
        </Link>
        , with its views, filters and CSV.
      </p>
      {crm.role === "owner" && <ChancesSettings crm={crm} />}
      {crm.role === "owner" ? (
        <section aria-labelledby="delete-title" className="flex flex-col gap-3 border-t border-border pt-6">
          <h3 id="delete-title" className="text-base">
            Delete this CRM
          </h3>
          {problem && <p role="alert">{problem}</p>}
          <Ask
            label="Delete this CRM"
            question={`Delete the CRM ${crm.title} and its book, with every row in it? This cannot be undone.`}
            yes="Delete the CRM"
            no="Keep it"
            disabled={busy}
            onYes={remove}
          />
        </section>
      ) : (
        <p className="text-sm">Only the team&apos;s owner can delete this CRM.</p>
      )}
    </section>
  );
}
