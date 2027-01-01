"use client";

import { useRouter } from "next/navigation";
import { useId, useState } from "react";
import { AiLeft } from "@/components/ai-left";
import { useSession } from "@/components/session";
import { Talk } from "@/components/talk";
import { formApps, type FormDraft, type TeamSummary } from "@/lib/api";
import { KIND_WORDS } from "@/lib/form-design";

/** Describe a form in a sentence. The draft is shown first and saved only when the person makes it. */
export function DescribeForm({ team }: { team: TeamSummary }) {
  const { fail } = useSession();
  const router = useRouter();
  const id = useId();
  const [text, setText] = useState("");
  const [draft, setDraft] = useState<FormDraft | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  async function write(event: React.FormEvent) {
    event.preventDefault();
    setBusy(true);
    setError("");
    try {
      setDraft(await formApps.describe(team.id, text.trim()));
    } catch (failure) {
      setError(fail(failure));
    } finally {
      setBusy(false);
    }
  }

  async function make(chosen: FormDraft) {
    setBusy(true);
    setError("");
    try {
      const made = await formApps.make(team.id, { title: chosen.title, design: chosen.design });
      router.push(`/forms/${made.id}`);
    } catch (failure) {
      setError(fail(failure));
      setBusy(false);
    }
  }

  return (
    // The heading is the panel's title, so this part starts with the words it needs.
    <section aria-label="Describe your form" className="flex flex-col gap-3">
      <p className="text-muted">Say what the form should ask. You see the draft before it is made.</p>
      <AiLeft />
      {!draft && (
        <form className="flex flex-col gap-3" onSubmit={write}>
          <label htmlFor={`${id}-text`}>What should the form ask?</label>
          <textarea id={`${id}-text`} className="input w-full" rows={3} maxLength={2000} value={text} disabled={busy} onChange={(event) => setText(event.target.value)} />
          <Talk />
          <div>
            <button type="submit" className="button" disabled={busy || text.trim() === ""}>
              Write a draft
            </button>
          </div>
        </form>
      )}
      {draft && <Draft draft={draft} busy={busy} onMake={make} onChange={() => setDraft(null)} />}
      {error && (
        <p role="alert">{error}</p>
      )}
    </section>
  );
}

function Draft({ draft, busy, onMake, onChange }: { draft: FormDraft; busy: boolean; onMake: (draft: FormDraft) => void; onChange: () => void }) {
  const count = draft.design.pages.reduce((sum, page) => sum + page.questions.length, 0);
  return (
    <div className="flex flex-col gap-2">
      <h3 className="font-medium">{draft.title}</h3>
      <p>{count === 1 ? "1 question" : `${count} questions`}</p>
      <ul className="list-disc pl-6">
        {draft.design.pages.flatMap((page) =>
          page.questions.map((question) => (
            <li key={`${page.key}-${question.key}`}>
              {question.label} ({KIND_WORDS[question.kind]})
            </li>
          )),
        )}
      </ul>
      <div className="mt-2 flex flex-wrap gap-3">
        <button type="button" className="button" disabled={busy} onClick={() => onMake(draft)}>
          Make this form
        </button>
        <button type="button" className="button-quiet" disabled={busy} onClick={onChange}>
          Change the words
        </button>
      </div>
    </div>
  );
}
