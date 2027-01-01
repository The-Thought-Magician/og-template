"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useEffect, useState } from "react";
import { Builder } from "@/components/forms-app/builder";
import { Confirm } from "@/components/forms-app/confirm";
import { Outline } from "@/components/forms-app/outline";
import { Preview } from "@/components/forms-app/preview";
import { Results } from "@/components/forms-app/results";
import { Share } from "@/components/forms-app/share";
import { Settings } from "@/components/forms-app/settings";
import { useSession } from "@/components/session";
import { ApiError, formApps, type FormApp, type FormClosedBy, type FormDesign } from "@/lib/api";
import { dropUnsaved, keepUnsaved, settingsProblem, unsavedDesign } from "@/lib/form-design";

/**
 * The builder of one form: the questions at the left, how it looks at the right. It keeps the design until
 * Save sends the whole of it. Leaving with changes that are not saved asks first.
 */
export function Editor({ form, show }: { form: FormApp; show: string }) {
  const { fail } = useSession();
  // A viewer reads the form only. Only an owner makes the public link.
  const editable = form.role !== "viewer";
  const router = useRouter();
  const [saved, setSaved] = useState<FormDesign>(form.design);
  const [design, setDesign] = useState<FormDesign>(form.design);
  // A design kept from a visit that went Back with changes not saved. It is offered before the form is shown as it is saved.
  const [offer] = useState<FormDesign>(() => unsavedDesign(form.id, form.design) ?? form.design);
  const [asking, setAsking] = useState(offer !== form.design);
  const [index, setIndex] = useState(0);
  const [busy, setBusy] = useState(false);
  const [news, setNews] = useState("");
  const [error, setError] = useState("");
  // The server's sentence when a removed question has answers, and no choice has been made yet.
  const [answers, setAnswers] = useState<string | null>(null);
  // The address of the link being left, or "" when no link is waiting for an answer.
  const [leaving, setLeaving] = useState("");
  const [closedBy, setClosedBy] = useState<FormClosedBy | null>(form.closed_by);
  const dirty = JSON.stringify(design) !== JSON.stringify(saved);
  const problem = settingsProblem(design);

  // The changes stay in this browser's session until they are saved or thrown away, so a visit Back keeps them.
  useEffect(() => {
    if (dirty && !asking) keepUnsaved(form.id, design);
  }, [asking, dirty, design, form.id]);

  useEffect(() => {
    if (!dirty) return;
    const warn = (event: BeforeUnloadEvent) => event.preventDefault();
    window.addEventListener("beforeunload", warn);
    return () => window.removeEventListener("beforeunload", warn);
  }, [dirty]);

  // A link to another page of the site asks first when there are changes. The sections of this form stay as they are.
  useEffect(() => {
    if (!dirty) return;
    const ask = (event: MouseEvent) => {
      const href = (event.target as HTMLElement).closest("a[href]")?.getAttribute("href");
      if (!href?.startsWith("/") || href.startsWith(`/forms/${form.id}`)) return;
      event.preventDefault();
      event.stopPropagation();
      setLeaving(href);
    };
    document.addEventListener("click", ask, true);
    return () => document.removeEventListener("click", ask, true);
  }, [dirty, form.id]);

  async function save(extra: { confirm?: boolean; delete_columns?: boolean } = {}) {
    setBusy(true);
    setError("");
    setNews("");
    setAnswers(null);
    try {
      await formApps.saveDesign(form.id, { design, ...extra });
      setSaved(design);
      dropUnsaved(form.id);
      setNews("Saved.");
    } catch (failure) {
      if (failure instanceof ApiError && failure.status === 409 && !extra.confirm) setAnswers(failure.message);
      else setError(fail(failure));
    } finally {
      setBusy(false);
    }
  }

  // Opening and closing by hand takes effect at once, so it does not wait for Save.
  async function toggle(open: boolean) {
    setBusy(true);
    setError("");
    try {
      await formApps.setOpen(form.id, open);
      setClosedBy(open ? null : "hand");
    } catch (failure) {
      setError(fail(failure));
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="flex min-h-0 flex-1 flex-col gap-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <Link href="/forms" className="link">
          Back to forms
        </Link>
        <div className="flex flex-wrap items-center gap-3">
          <p role="status">{dirty ? "You have changes that are not saved." : news}</p>
          {editable && (show === "questions" || show === "settings") && (
            <button type="button" className="button" disabled={busy || !dirty || problem !== null} onClick={() => void save()}>
              Save the form
            </button>
          )}
        </div>
      </div>
      {error && (
        <p role="alert" className="mt-2">
          {error}
        </p>
      )}
      {problem && dirty && (
        <p role="alert" className="mt-2">
          {problem}
        </p>
      )}
      <Confirm
        open={asking}
        title="You have changes that are not saved."
        text="Bring them back to go on from there, or throw them away."
        onClose={() => setAsking(false)}
        choices={[
          {
            label: "Bring them back",
            choose: () => {
              setDesign(offer);
              setAsking(false);
            },
          },
          {
            label: "Throw them away",
            choose: () => {
              dropUnsaved(form.id);
              setAsking(false);
            },
            quiet: true,
          },
        ]}
      />
      {show === "settings" && (
        <div className="min-h-0 flex-1 overflow-y-auto">
          {editable ? (
            <Settings design={design} closedBy={closedBy} busy={busy} onDesign={setDesign} onOpen={(open) => void toggle(open)} />
          ) : (
            <p>Only a member of the team can change the settings.</p>
          )}
        </div>
      )}
      {show === "results" && (
        <div className="min-h-0 flex-1 overflow-y-auto">
          <Results formId={form.id} bookId={form.book_id} tableId={form.table_id} title={form.title} design={design} />
        </div>
      )}
      {show === "share" && (
        <div className="min-h-0 flex-1 overflow-y-auto">{form.role === "owner" ? <Share form={form} sites={design.embed_sites} /> : <p>Only the owner of the team can share the form.</p>}</div>
      )}
      {show === "questions" &&
        (editable ? (
          <div className="grid min-h-0 flex-1 gap-6 lg:grid-cols-2">
            <div className="min-h-0 lg:overflow-y-auto">
              <Builder design={design} index={index} disabled={busy} onDesign={setDesign} onPage={setIndex} />
            </div>
            <Preview page={design.pages[index]} button={design.button} />
          </div>
        ) : (
          <div className="min-h-0 flex-1 overflow-y-auto">
            <Outline design={design} />
          </div>
        ))}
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
        open={leaving !== ""}
        title="Leave without saving?"
        text="Your changes to this form are not saved."
        onClose={() => setLeaving("")}
        choices={[
          { label: "Leave without saving", choose: () => router.push(leaving) },
          { label: "Stay here", choose: () => setLeaving(""), quiet: true },
        ]}
      />
    </div>
  );
}
