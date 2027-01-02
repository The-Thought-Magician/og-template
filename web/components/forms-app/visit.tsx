"use client";

import { type FormEvent, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { useFocusAfter } from "@/components/forms-app/focus-after";
import { Frame } from "@/components/form/frame";
import { VisitEnd } from "@/components/forms-app/visit-end";
import { VisitQuestion } from "@/components/forms-app/visit-question";
import { useSession } from "@/components/session";
import { DOTS } from "@/lib/boards";
import { put } from "@/lib/files";
import { ApiError, api, formVisit, type BoardColour, type FormDesign, type FormQuestion, type FormThanks } from "@/lib/api";
import { cellsFor, clearDraft, filesOf, problemsOf, progressWords, readDraft, stepsOf, writeDraft } from "@/lib/form-visit";

const NONE: FormQuestion[] = [];
const SEND_WORDS = "Check the answer marked below.";

/**
 * A number key, with no text being typed, picks the choice with that number in the question it is in. A choice
 * question also takes its letter: A is the first choice. Enter on a ticked or picked choice sends the step, as
 * the hint under the button says. The focus may be on the page around the form, as it is after a step opens, so
 * the key counts anywhere on the form.
 */
function pickNumber(event: KeyboardEvent, box: HTMLElement) {
  const target = event.target as HTMLElement;
  const choiceInput = target.matches('input[type="radio"], input[type="checkbox"]');
  const typing = target.matches("input, textarea, select") && !choiceInput;
  const inside = box.contains(target) || target === document.body;
  if (!inside || typing || event.ctrlKey || event.metaKey || event.altKey) return;
  const groups = box.querySelectorAll("fieldset");
  const group = target.closest("fieldset") ?? (groups.length === 1 ? groups[0] : null);
  const letters = group?.hasAttribute("data-letters") ?? false;
  if (event.key === "Enter" && choiceInput) {
    box.querySelector("form")?.requestSubmit();
    return;
  }
  const letter = /^[a-z]$/i.test(event.key) && letters;
  if (!letter && !/^[0-9]$/.test(event.key)) return;
  // A scale starts at 0, so its key 0 is its first box; the choices and a rating start at 1.
  const first = letter ? 0 : Number(group?.dataset.first ?? 1);
  const index = letter ? event.key.toLowerCase().charCodeAt(0) - "a".charCodeAt(0) : Number(event.key) - first;
  const inputs = group?.querySelectorAll<HTMLInputElement>('input[type="radio"], input[type="checkbox"]');
  inputs?.[index]?.click();
}

/** One step, which moves in from the side in 150ms. Nothing moves for a reader who asks for less motion. */
function Step({ children }: { children: React.ReactNode }) {
  const [shown, setShown] = useState(false);
  useEffect(() => {
    const frame = requestAnimationFrame(() => setShown(true));
    return () => cancelAnimationFrame(frame);
  }, []);
  return <div className={`grid gap-6 transition duration-150 ease-out motion-reduce:transition-none ${shown ? "translate-x-0 opacity-100" : "translate-x-3 opacity-0"}`}>{children}</div>;
}

/**
 * A form app, answered step by step: a question at a time, or a page at a time. The answers are kept in this
 * browser until the form is sent. The server decides in the end, and its sentences are shown where they belong.
 */
export function Visit({ token, title, design, closed }: { token: string; title: string; design: FormDesign; closed?: string }) {
  const { fail } = useSession();
  const [values, setValues] = useState<Record<string, unknown>>(() => readDraft(token));
  const [at, setAt] = useState(0);
  const [errors, setErrors] = useState<Record<string, string>>({});
  const [sending, setSending] = useState<Record<string, { name: string; words: string }>>({});
  const [problem, setProblem] = useState("");
  const [busy, setBusy] = useState(false);
  const [thanks, setThanks] = useState<FormThanks | null>(null);
  const scope = useRef<HTMLDivElement>(null);
  const focusAfter = useFocusAfter(scope);
  const uploading = useRef<AbortController | null>(null);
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

  useEffect(() => () => uploading.current?.abort(), []);

  // Before the paint, so that a key pressed as soon as the question shows is not lost.
  useLayoutEffect(() => {
    const box = scope.current;
    if (!box) return;
    const listener = (event: KeyboardEvent) => pickNumber(event, box);
    document.addEventListener("keydown", listener);
    return () => document.removeEventListener("keydown", listener);
  }, [closed, thanks]);

  function change(key: string, value: unknown) {
    setValues((all) => ({ ...all, [key]: value }));
    setErrors((all) => ({ ...all, [key]: "" }));
  }

  // A file question holds its files in a list; each one is taken off the list by its id.
  function removeFile(key: string, id: string) {
    setValues((all) => ({ ...all, [key]: filesOf(all[key]).filter((file) => file.id !== id) }));
  }

  // The file goes to the storage in the answer's own steps: its address, the bytes, then the check that it arrived.
  async function attach(question: FormQuestion, file: File) {
    const controller = new AbortController();
    uploading.current = controller;
    const words = (text: string) => setSending({ [question.key]: { name: file.name, words: text } });
    setBusy(true);
    setErrors((all) => ({ ...all, [question.key]: "" }));
    try {
      words("Sending the file...");
      const sent = await formVisit.sendFile({ token, question: question.key, name: file.name, size: file.size, type: file.type });
      await put(sent.upload, file, (percent) => words(`Sending the file: ${percent}%`), controller.signal);
      words("Checking the file...");
      await formVisit.finishFile({ token, id: sent.id, secret: sent.secret });
      setValues((all) => ({ ...all, [question.key]: [...filesOf(all[question.key]), { id: sent.id, secret: sent.secret, name: file.name }] }));
    } catch (failure) {
      setErrors((all) => ({ ...all, [question.key]: fail(failure) }));
    } finally {
      setSending({});
      setBusy(false);
    }
  }

  async function send() {
    const cells: Record<string, unknown> = {};
    for (const question of steps.flat()) for (const [column, value] of cellsFor(question, values[question.key])) cells[column] = value;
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
        setProblem(SEND_WORDS);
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
      setProblem(SEND_WORDS);
      return;
    }
    setProblem("");
    if (last) {
      void send();
      return;
    }
    setAt(current + 1);
    focusAfter("question");
  }

  if (thanks) {
    return (
      <Frame>
        <VisitEnd design={design} thanks={thanks} questions={steps.flat()} />
      </Frame>
    );
  }
  if (closed) {
    return (
      <Frame>
        <h1>{title}</h1>
        <p role="status">{closed}</p>
      </Frame>
    );
  }

  // The bar is the share of the steps that are done, in the form's own colour. It sits over the top edge, so the
  // frame keeps its full screen height and the page does not scroll a few pixels for it.
  const share = steps.length > 0 ? ((current + 1) / steps.length) * 100 : 0;
  return (
    <div ref={scope} className="relative">
      <div role="progressbar" aria-label="Progress" aria-valuemin={0} aria-valuemax={steps.length} aria-valuenow={current + 1} className="absolute inset-x-0 top-0 h-1 bg-border">
        <div className={`h-full transition-[width] duration-150 motion-reduce:transition-none ${DOTS[design.colour as BoardColour] ?? DOTS.blue}`} style={{ width: `${share}%` }} />
      </div>
      <Frame>
        <h1 tabIndex={-1} data-focus="title" className="text-base font-normal text-muted">
          {title}
        </h1>
        {current === 0 && design.cover && <p className="text-2xl leading-snug font-medium whitespace-pre-line">{design.cover}</p>}
        <p className="text-sm text-muted">{steps.length > 0 && progressWords(steps, current, design.step)}</p>
        <form noValidate aria-label={title} className="flex flex-col gap-6" onSubmit={next}>
          <Step key={current}>
            {step.map((question: FormQuestion) => (
              <VisitQuestion
                key={question.key}
                question={question}
                value={values[question.key]}
                error={errors[question.key] || undefined}
                busy={busy}
                sending={sending[question.key]}
                onChange={(value) => change(question.key, value)}
                onFile={(file) => void attach(question, file)}
                onRemove={(id) => removeFile(question.key, id)}
              />
            ))}
          </Step>
          {problem && <p role="alert">{problem}</p>}
          <div className="flex flex-wrap items-center gap-3">
            {current > 0 && (
              <button
                type="button"
                className="button-quiet"
                disabled={busy}
                onClick={() => {
                  setAt(current - 1);
                  focusAfter("question");
                }}
              >
                Back
              </button>
            )}
            <button className="button" disabled={busy}>
              {last ? design.button : "Next"}
            </button>
            <span className="hidden text-xs text-muted pointer-fine:inline">Press Enter</span>
            {Object.keys(values).length > 0 && (
              <button
                type="button"
                className="button-quiet"
                disabled={busy}
                onClick={() => {
                  clearDraft(token);
                  setValues({});
                  setAt(0);
                  focusAfter("title");
                }}
              >
                Start again
              </button>
            )}
          </div>
        </form>
      </Frame>
    </div>
  );
}
