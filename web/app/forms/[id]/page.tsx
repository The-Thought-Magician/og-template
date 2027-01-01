"use client";

import Link from "next/link";
import { notFound, useParams, useSearchParams } from "next/navigation";
import { Suspense, useCallback, useEffect, useState } from "react";
import { Editor } from "@/components/forms-app/editor";
import { Page } from "@/components/page";
import { useSession, useSignedIn } from "@/components/session";
import { type ApiError, formApps, type FormApp, type Role } from "@/lib/api";
import { roleOf } from "@/lib/form-role";

export default function FormBuilder() {
  const user = useSignedIn();
  if (!useSession().config.forms_app) notFound();
  const { id } = useParams<{ id: string }>();
  return (
    user && (
      <Suspense>
        <Loaded key={id} id={id} />
      </Suspense>
    )
  );
}

const SECTIONS = [
  ["questions", "Questions"],
  ["settings", "Settings"],
  ["results", "Results"],
  ["share", "Share"],
];

/** Loads the form, then shows its builder. A form that cannot be read says why. */
function Loaded({ id }: { id: string }) {
  const { fail } = useSession();
  const show = useSearchParams().get("show") ?? "questions";
  const [form, setForm] = useState<FormApp | null>(null);
  const [role, setRole] = useState<Role | null>(null);
  const [error, setError] = useState("");

  // The form and the caller's role in its team load together, so the page never shows a control before it knows the role.
  const load = useCallback(
    () =>
      Promise.all([formApps.show(id), roleOf(id)]).then(
        ([loaded, who]) => {
          setForm(loaded);
          setRole(who);
        },
        (failure: ApiError) => setError(fail(failure)),
      ),
    [id, fail],
  );

  useEffect(() => {
    void load();
  }, [load]);

  return (
    <Page title={form?.title ?? "Form"}>
      {error && (
        <p role="alert" className="mt-4">
          {error}
        </p>
      )}
      {!form && !error && (
        <p role="status" className="mt-4">
          Loading
        </p>
      )}
      {form && (
        <>
          <nav aria-label="Sections of the form" className="mt-4 flex flex-wrap gap-2">
            {SECTIONS.map(([key, words]) => (
              <Link key={key} href={key === "questions" ? `/forms/${id}` : `/forms/${id}?show=${key}`} aria-current={show === key ? "page" : undefined} className={show === key ? "button" : "button-quiet"}>
                {words}
              </Link>
            ))}
          </nav>
          <Editor form={form} show={show} role={role} />
        </>
      )}
    </Page>
  );
}
