"use client";

import { useEffect, useMemo, useRef, useState, type FormEvent } from "react";
import { VisitEnd } from "@/components/forms-app/visit-end";
import { VisitQuestion } from "@/components/forms-app/visit-question";
import { useSession } from "@/components/session";
import { ApiError, api, formVisit, type FormDesign, type FormQuestion, type FormThanks } from "@/lib/api";
import { cellFor, clearDraft, problemsOf, progressWords, readDraft, stepsOf, writeDraft } from "@/lib/form-visit";

const NONE: FormQuestion[] = [];

/**
 * A form app, answered step by step: a question at a time, or a page at a time. The answers are kept in this
 * browser until the form is sent. The server decides in the end, and its sentences are shown where they belong.
 */
export function Visit({ token, title, design, closed }: { token: string; title: string; design: FormDesign; closed?: string }) {
  const { fail } = useSession();
  const [values, setValues] = useState<Record<string, unknown>>(() => readDraft(token));
  const [at, setAt] = useState(0);
  const [errors, setErrors] = useState<Record<string, string>>({});
  const [problem, setProblem] = useState("");
  const [busy, setBusy] = useState(false);
  const [thanks, setThanks] = useState<FormThanks | null>(null);
  const heading = useRef<HTMLHeadingElement>(null);
  const steps = useMemo(() => stepsOf(design, values), [design, values]);
  const current = Math.min(at, Math.max(steps.length - 1, 0));
  const step = steps[current] ?? NONE;
  const last = current >= steps.length - 1;

  useEffect(() => {
    if (!thanks) writeDraft(token, values);
  }, [token, values, thanks]);

  useEffect(() => {
    void formVisit.progress({ token, event: "start" }).catch(() => undefined);
  }, [token]);

  useEffect(() => {
    // A visitor who leaves shows where they left. A failure here is silent.
    const left = () => {
      const key = step[0]?.key;
      if (!thanks && key) void formVisit.progress({ token, event: "left", question: key }).catch(() => undefined);
    };
    window.addEventListener("pagehide", left);
    return () => window.removeEventListener("pagehide", left);
  }, [token, step, thanks]);

  useEffect(() => {
    heading.current?.focus();
  }, [current]);

  function change(key: string, value: unknown) {
    setValues((all) => ({ ...all, [key]: value }));
    setErrors((all) => ({ ...all, [key]: "" }));
  }

  async function send() {
    const cells: Record<string, unknown> = {};
    for (const question of steps.flat()) {
      const cell = cellFor(question, values[question.key]);
      if (question.column && cell !== undefined) cells[question.column] = cell;
    }
    setBusy(true);
    setProblem("");
    try {
      const answer = await api<FormThanks>("POST", "/api/forms/send", { token, cells });
      clearDraft(token);
      setThanks(answer);
      void formVisit.progress({ token, event: "finish" }).catch(() => undefined);
    } catch (failure) {
      const detail = fail(failure);
      const found = failure instanceof ApiError && failure.status === 422 ? steps.flat().find((question) => detail.startsWith(`${question.label}:`) || detail === `${question.label} is required.`) : undefined;
      if (found) {
        setErrors({ [found.key]: detail });
        setAt(steps.findIndex((step) => step.includes(found)));
        setProblem("Check the answer marked below.");
      } else {
        setProblem(detail);
      }
    } finally {
      setBusy(false);
    }
  }

  function next(event: FormEvent) {
    event.preventDefault();
    const found = problemsOf(step, values);
    setErrors(found);
    if (Object.keys(found).length > 0) {
      setProblem("Check the answer marked below.");
      return;
    }
    setProblem("");
    if (last) void send();
    else setAt(current + 1);
  }

  // A number key picks the choice with that number, when no text is being typed.
  function pick(event: React.KeyboardEvent<HTMLFormElement>) {
    const target = event.target as HTMLElement;
    if (!/^[1-9]$/.test(event.key) || target.tagName === "TEXTAREA" || (target.tagName === "INPUT" && (target as HTMLInputElement).type === "text")) return;
    const radios = event.currentTarget.querySelectorAll<HTMLInputElement>('input[type="radio"]');
    radios[Number(event.key) - 1]?.click();
  }

  if (thanks) {
    return <VisitEnd design={design} thanks={thanks} questions={steps.flat()} />;
  }
  if (closed) {
    return (
      <>
        <h1>{title}</h1>
        <p role="status" className="mt-6">
          {closed}
        </p>
      </>
    );
  }

  return (
    <>
      <h1 tabIndex={-1} ref={heading}>
        {title}
      </h1>
      {design.cover && <p className="mt-4 whitespace-pre-line">{design.cover}</p>}
      <p className="mt-4 text-muted">{steps.length > 0 && progressWords(steps, current, design.step)}</p>
      <form noValidate aria-label={title} className="mt-6 flex max-w-xl flex-col gap-6" onSubmit={next} onKeyDown={pick}>
        {step.map((question: FormQuestion) => (
          <VisitQuestion key={question.key} question={question} value={values[question.key]} error={errors[question.key] || undefined} onChange={(value) => change(question.key, value)} />
        ))}
        {problem && <p role="alert">{problem}</p>}
        <div className="flex flex-wrap gap-3">
          {current > 0 && (
            <button type="button" className="button-quiet" disabled={busy} onClick={() => setAt(current - 1)}>
              Back
            </button>
          )}
          <button className="button" disabled={busy}>
            {last ? design.button : "Next"}
          </button>
          {Object.keys(values).length > 0 && (
            <button
              type="button"
              className="button-quiet"
              disabled={busy}
              onClick={() => {
                clearDraft(token);
                setValues({});
                setAt(0);
              }}
            >
              Start again
            </button>
          )}
        </div>
      </form>
    </>
  );
}
