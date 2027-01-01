"use client";

import { notFound, useParams, useSearchParams } from "next/navigation";
import { Suspense, useCallback, useEffect, useState } from "react";
import { Editor } from "@/components/forms-app/editor";
import { Page } from "@/components/page";
import { useSession, useSignedIn } from "@/components/session";
import { Tabs } from "@/components/tabs";
import { type ApiError, formApps, type FormApp } from "@/lib/api";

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
  const [error, setError] = useState("");

  // The form comes with the caller's role in its team, so the page never shows a control before it knows the role.
  const load = useCallback(
    () => formApps.show(id).then(setForm, (failure: ApiError) => setError(fail(failure))),
    [id, fail],
  );

  useEffect(() => {
    void load();
  }, [load]);

  return (
    <Page title={form?.title ?? "Form"} wide fill tabs={<Tabs label="Sections of the form" items={SECTIONS.map(([key, title]) => ({ key, title, href: key === "questions" ? `/forms/${id}` : `/forms/${id}?show=${key}` }))} current={show} />}>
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
      {form && <Editor form={form} show={show} />}
    </Page>
  );
}
