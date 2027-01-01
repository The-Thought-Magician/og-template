"use client";

import { useId, useRef } from "react";
import { useFocusAfter } from "@/components/forms-app/focus-after";
import { NUMBERS, NumberRow } from "@/components/forms-app/number-row";
import type { FormQuestion } from "@/lib/api";
import { FILES_PER_QUESTION, filesOf, gridOf, type SentFile } from "@/lib/form-visit";

// The letter a choice takes on screen and on the keyboard: A is the first choice.
const LETTERS = "ABCDEFGHIJKLMNOPQRSTUVWXYZ";

const TYPES: Record<string, string> = { text: "text", url: "url", email: "email", phone: "tel", number: "number", date: "date" };

/** The same list with two items swapped, as a ranking moves one choice up or down. */
function swapped(order: string[], at: number, to: number): string[] {
  const next = [...order];
  [next[at], next[to]] = [next[to], next[at]];
  return next;
}

// A choice is a large row to press, with its letter at the right.
const CHOICE = "flex min-h-12 cursor-pointer items-center gap-3 rounded-md border border-control px-3 py-2 text-base has-[:checked]:border-accent hover:bg-border/40 motion-reduce:transition-none";

function Letter({ at }: { at: number }) {
  return (
    <kbd aria-hidden="true" className="flex size-6 shrink-0 items-center justify-center rounded-md border border-border font-sans text-xs text-muted">
      {LETTERS[at] ?? ""}
    </kbd>
  );
}

/**
 * One question as a visitor answers it. Errors sit next to the question they are about. `sending` is the file that
 * is on its way, with the words of its progress; it is empty when nothing is sent.
 */
export function VisitQuestion({
  question,
  value,
  error,
  busy,
  sending,
  onChange,
  onFile,
  onRemove,
}: {
  question: FormQuestion;
  value: unknown;
  error?: string;
  busy: boolean;
  sending?: { name: string; words: string };
  onChange: (value: unknown) => void;
  onFile: (file: File) => void;
  onRemove: (id: string) => void;
}) {
  const id = useId();
  const scope = useRef<HTMLDivElement>(null);
  const focusAfter = useFocusAfter(scope);
  const described = [question.help ? `${id}-help` : "", error ? `${id}-error` : ""].filter(Boolean).join(" ") || undefined;
  const required = question.required ? " (required)" : "";
  const names = question.choices.flatMap((choice) => (choice.id ? [{ id: choice.id, name: choice.name }] : []));
  const chosen = typeof value === "string" ? value : "";
  const ticked = Array.isArray(value) ? (value as string[]) : [];
  // A ranking lists the choices in the order chosen, and in their own order until one is moved.
  const ranked = (Array.isArray(value) ? (value as string[]) : names.map((choice) => choice.id)).flatMap((choiceId) => names.filter((choice) => choice.id === choiceId));
  const order = ranked.map((choice) => choice.id);
  const grid = gridOf(value);

  if (question.kind === "section") {
    return (
      <section data-focus="question" tabIndex={-1} className="grid gap-2">
        <h2 className="text-lg font-medium">{question.label}</h2>
        {question.help && <p>{question.help}</p>}
      </section>
    );
  }

  let control;
  if (question.kind === "checkbox") {
    control = (
      <label className="flex items-center gap-2">
        <input type="checkbox" className="size-5 accent-accent" checked={value === true} aria-describedby={described} aria-invalid={error ? true : undefined} onChange={(event) => onChange(event.target.checked)} />
        {question.label}
        {required}
      </label>
    );
  } else if (question.kind === "choice" || question.kind === "yes_no") {
    control = (
      <fieldset aria-describedby={described} data-letters="" className="grid gap-2">
        <legend className="font-medium">
          {question.label}
          {required}
        </legend>
        {names.map((choice, at) => (
          <label key={choice.id} className={CHOICE}>
            <input type="radio" name={id} value={choice.id} checked={chosen === choice.id} className="size-5 accent-accent" onChange={() => onChange(choice.id)} />
            <span className="min-w-0 flex-1 break-words">{choice.name}</span>
            <Letter at={at} />
          </label>
        ))}
      </fieldset>
    );
  } else if (question.kind === "choices") {
    control = (
      <fieldset aria-describedby={described} data-letters="" className="grid gap-2">
        <legend className="font-medium">
          {question.label}
          {required}
        </legend>
        {names.map((choice, at) => (
          <label key={choice.id} className={CHOICE}>
            <input type="checkbox" value={choice.id} checked={ticked.includes(choice.id)} className="size-5 accent-accent" onChange={(event) => onChange(event.target.checked ? [...ticked, choice.id] : ticked.filter((item) => item !== choice.id))} />
            <span className="min-w-0 flex-1 break-words">{choice.name}</span>
            <Letter at={at} />
          </label>
        ))}
      </fieldset>
    );
  } else if (question.kind === "ranking") {
    control = (
      <fieldset aria-describedby={described} className="grid gap-2">
        <legend className="font-medium">
          {question.label}
          {required}
        </legend>
        <ol className="grid gap-2">
          {ranked.map((choice, at) => {
            return (
              <li key={choice.id} className="flex flex-wrap items-center gap-2">
                <span className="min-w-0 flex-1 break-words">
                  {`${at + 1}. `}
                  {choice.name}
                </span>
                <button
                  type="button"
                  className="button-quiet"
                  data-focus={`up-${choice.id}`}
                  disabled={busy || at === 0}
                  aria-label={`Move ${choice.name} up`}
                  onClick={() => {
                    focusAfter(`up-${choice.id}`, `down-${choice.id}`);
                    onChange(swapped(order, at, at - 1));
                  }}
                >
                  Move up
                </button>
                <button
                  type="button"
                  className="button-quiet"
                  data-focus={`down-${choice.id}`}
                  disabled={busy || at === ranked.length - 1}
                  aria-label={`Move ${choice.name} down`}
                  onClick={() => {
                    focusAfter(`down-${choice.id}`, `up-${choice.id}`);
                    onChange(swapped(order, at, at + 1));
                  }}
                >
                  Move down
                </button>
              </li>
            );
          })}
        </ol>
      </fieldset>
    );
  } else if (question.kind === "matrix") {
    control = (
      <fieldset aria-describedby={described} className="grid gap-4">
        <legend className="font-medium">
          {question.label}
          {required}
        </legend>
        {question.rows.map((row) => {
          const column = row.column ?? "";
          return (
            <fieldset key={row.label} className="grid gap-2">
              <legend>{row.label}</legend>
              {names.map((choice, at) => (
                <label key={choice.id} className="flex items-center gap-2">
                  <input type="radio" name={`${id}-${column}`} value={choice.id} checked={grid[column] === choice.id} className="size-5 accent-accent" onChange={() => onChange({ ...grid, [column]: choice.id })} />
                  <span>
                    {`${at + 1}. `}
                    {choice.name}
                  </span>
                </label>
              ))}
            </fieldset>
          );
        })}
      </fieldset>
    );
  } else if (question.kind === "scale" || question.kind === "rating") {
    const { from, to } = NUMBERS[question.kind];
    control = (
      <fieldset data-first={from} aria-describedby={described} className="grid gap-2">
        <legend className="font-medium">
          {question.label}
          {required}
        </legend>
        <NumberRow name={id} from={from} to={to} value={value} onChange={onChange} />
      </fieldset>
    );
  } else if (question.kind === "file") {
    const files: SentFile[] = filesOf(value);
    const full = files.length >= FILES_PER_QUESTION;
    control = (
      <div className="flex flex-col gap-2">
        <label htmlFor={id} className="flex flex-col gap-1">
          {question.label}
          {required}
        </label>
        {(files.length > 0 || sending) && (
          <ul className="grid gap-2">
            {files.map((file) => (
              <li key={file.id} className="flex flex-wrap items-center gap-2">
                <span className="min-w-0 flex-1 break-words">{file.name}</span>
                <span>Attached</span>
                <button
                  type="button"
                  className="button-quiet"
                  disabled={busy}
                  aria-label={`Remove ${file.name}`}
                  onClick={() => {
                    focusAfter("file", "question");
                    onRemove(file.id);
                  }}
                >
                  Remove
                </button>
              </li>
            ))}
            {sending && (
              <li className="flex flex-wrap items-center gap-2">
                <span className="min-w-0 flex-1 break-words">{sending.name}</span>
                <span role="status">{sending.words}</span>
              </li>
            )}
          </ul>
        )}
        <input
          id={id}
          type="file"
          data-focus="file"
          className="input"
          disabled={busy || full}
          aria-describedby={described}
          aria-invalid={error ? true : undefined}
          onChange={(event) => {
            const file = event.target.files?.[0];
            event.target.value = "";
            if (file) onFile(file);
          }}
        />
        {full && <p>{`A question takes at most ${FILES_PER_QUESTION} files. Remove one to add another.`}</p>}
      </div>
    );
  } else {
    control = (
      <label htmlFor={id} className="flex flex-col gap-1">
        {question.label}
        {required}
        {question.kind === "long_text" ? (
          <textarea id={id} className="input min-h-24" aria-describedby={described} aria-invalid={error ? true : undefined} value={typeof value === "string" ? value : ""} onChange={(event) => onChange(event.target.value)} />
        ) : (
          <input id={id} type={TYPES[question.kind]} className="input" aria-describedby={described} aria-invalid={error ? true : undefined} value={typeof value === "string" || typeof value === "number" ? String(value) : ""} onChange={(event) => onChange(event.target.value)} />
        )}
      </label>
    );
  }

  return (
    <div ref={scope} data-focus="question" tabIndex={-1} className="grid gap-1">
      {control}
      {question.help && (
        <p id={`${id}-help`} className="text-sm text-muted">
          {question.help}
        </p>
      )}
      {error && (
        <p id={`${id}-error`} className="fail">
          {error}
        </p>
      )}
    </div>
  );
}
