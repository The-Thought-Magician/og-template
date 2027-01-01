"use client";

import { useRouter } from "next/navigation";
import { useEffect, useId, useState } from "react";
import { useSession } from "@/components/session";
import { Talk } from "@/components/talk";
import { formApps, type FormTemplate, type TeamSummary } from "@/lib/api";

/** A new form: a name, and a start that is empty or one of ours. The form is made, then its builder opens. */
export function MakeForm({ team }: { team: TeamSummary }) {
  const { fail } = useSession();
  const router = useRouter();
  const id = useId();
  const [title, setTitle] = useState("");
  const [templates, setTemplates] = useState<FormTemplate[]>([]);
  const [start, setStart] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const chosen = templates.find((template) => template.key === start);

  useEffect(() => {
    formApps.templates(team.id).then(setTemplates, (failure: unknown) => setError(fail(failure)));
  }, [team.id, fail]);

  async function make(event: React.FormEvent) {
    event.preventDefault();
    setBusy(true);
    setError("");
    try {
      const made = await formApps.make(team.id, { title: title.trim(), template: start || undefined });
      router.push(`/forms/${made.id}`);
    } catch (failure) {
      setError(fail(failure));
      setBusy(false);
    }
  }

  return (
    <form className="panel mt-6 flex flex-col gap-3" onSubmit={make} aria-labelledby={`${id}-heading`}>
      <h3 id={`${id}-heading`} className="text-lg font-medium">
        Make a form
      </h3>
      <label htmlFor={`${id}-title`}>Form name</label>
      <input id={`${id}-title`} className="input" maxLength={200} value={title} disabled={busy} onChange={(event) => setTitle(event.target.value)} />
      <Talk />
      <label htmlFor={`${id}-start`}>Start from</label>
      <select id={`${id}-start`} className="input" value={start} disabled={busy} onChange={(event) => setStart(event.target.value)}>
        <option value="">An empty form</option>
        {templates.map((template) => (
          <option key={template.key} value={template.key}>
            {template.title}
          </option>
        ))}
      </select>
      {chosen && <p className="text-muted">{chosen.about}</p>}
      {error && (
        <p role="alert">{error}</p>
      )}
      <div>
        <button type="submit" className="button" disabled={busy || title.trim() === ""}>
          Make the form
        </button>
      </div>
    </form>
  );
}
