"use client";

import { notFound, useParams } from "next/navigation";
import { Suspense, useCallback, useEffect, useState } from "react";
import { Editor } from "@/components/forms-app/editor";
import { Page } from "@/components/page";
import { useSession, useSignedIn } from "@/components/session";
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

/** Loads the form, then shows its builder. A form that cannot be read says why. */
function Loaded({ id }: { id: string }) {
  const { fail } = useSession();
  const [form, setForm] = useState<FormApp | null>(null);
  const [error, setError] = useState("");

  const load = useCallback(() => formApps.show(id).then(setForm, (failure: ApiError) => setError(fail(failure))), [id, fail]);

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
      {form && <Editor form={form} />}
    </Page>
  );
}
