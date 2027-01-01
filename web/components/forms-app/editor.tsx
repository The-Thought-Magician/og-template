"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useEffect, useState } from "react";
import { Builder } from "@/components/forms-app/builder";
import { Confirm } from "@/components/forms-app/confirm";
import { Preview } from "@/components/forms-app/preview";
import { useSession } from "@/components/session";
import { ApiError, formApps, type FormApp, type FormDesign } from "@/lib/api";

/**
 * The builder of one form: the questions at the left, how it looks at the right. It keeps the design until
 * Save sends the whole of it. Leaving with changes that are not saved asks first.
 */
export function Editor({ form }: { form: FormApp }) {
  const { fail } = useSession();
  const router = useRouter();
  const [saved, setSaved] = useState<FormDesign>(form.design);
  const [design, setDesign] = useState<FormDesign>(form.design);
  const [index, setIndex] = useState(0);
  const [busy, setBusy] = useState(false);
  const [news, setNews] = useState("");
  const [error, setError] = useState("");
  // The server's sentence when a removed question has answers, and no choice has been made yet.
  const [answers, setAnswers] = useState<string | null>(null);
  const [leaving, setLeaving] = useState(false);
  const dirty = JSON.stringify(design) !== JSON.stringify(saved);

  useEffect(() => {
    if (!dirty) return;
    const warn = (event: BeforeUnloadEvent) => event.preventDefault();
    window.addEventListener("beforeunload", warn);
    return () => window.removeEventListener("beforeunload", warn);
  }, [dirty]);

  async function save(extra: { confirm?: boolean; delete_columns?: boolean } = {}) {
    setBusy(true);
    setError("");
    setNews("");
    setAnswers(null);
    try {
      await formApps.saveDesign(form.id, { design, ...extra });
      setSaved(design);
      setNews("Saved.");
    } catch (failure) {
      if (failure instanceof ApiError && failure.status === 409 && !extra.confirm) setAnswers(failure.message);
      else setError(fail(failure));
    } finally {
      setBusy(false);
    }
  }

  return (
    <>
      <div className="mt-4 flex flex-wrap items-center gap-3">
        <Link
          href="/forms"
          className="link"
          onClick={(event) => {
            if (!dirty) return;
            event.preventDefault();
            setLeaving(true);
          }}
        >
          Back to forms
        </Link>
        <button type="button" className="button" disabled={busy || !dirty} onClick={() => void save()}>
          Save the form
        </button>
        <p role="status">{dirty ? "You have changes that are not saved." : news}</p>
      </div>
      {error && (
        <p role="alert" className="mt-2">
          {error}
        </p>
      )}
      <div className="mt-6 grid gap-6 lg:grid-cols-2">
        <Builder design={design} index={index} disabled={busy} onDesign={setDesign} onPage={setIndex} />
        <Preview page={design.pages[index]} button={design.button} />
      </div>
      <Confirm
        open={answers !== null}
        title="Some questions have answers"
        text={answers ?? ""}
        busy={busy}
        onClose={() => setAnswers(null)}
        choices={[
          { label: "Keep the answers", choose: () => void save({ confirm: true, delete_columns: false }) },
          { label: "Delete the answers too", choose: () => void save({ confirm: true, delete_columns: true }) },
          { label: "Cancel", choose: () => setAnswers(null), quiet: true },
        ]}
      />
      <Confirm
        open={leaving}
        title="Leave without saving?"
        text="Your changes to this form are not saved."
        onClose={() => setLeaving(false)}
        choices={[
          { label: "Leave without saving", choose: () => router.push("/forms") },
          { label: "Stay here", choose: () => setLeaving(false), quiet: true },
        ]}
      />
    </>
  );
}
