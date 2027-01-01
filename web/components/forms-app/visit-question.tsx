"use client";

import { useId, useRef } from "react";
import { useFocusAfter } from "@/components/forms-app/focus-after";
import type { FormQuestion } from "@/lib/api";
import { gridOf } from "@/lib/form-visit";

const TYPES: Record<string, string> = { text: "text", url: "url", email: "email", phone: "tel", number: "number", date: "date", scale: "number" };

/** The same list with two items swapped, as a ranking moves one choice up or down. */
function swapped(order: string[], at: number, to: number): string[] {
  const next = [...order];
  [next[at], next[to]] = [next[to], next[at]];
  return next;
}

/**
 * One question as a visitor answers it. Errors sit next to the question they are about. `sending` is the words of
 * a file that is on its way; it is empty when nothing is sent.
 */
export function VisitQuestion({
  question,
  value,
  error,
  busy,
  sending,
  onChange,
  onFile,
}: {
  question: FormQuestion;
  value: unknown;
  error?: string;
  busy: boolean;
  sending: string;
  onChange: (value: unknown) => void;
  onFile: (file: File) => void;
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
  const attached = Object.keys(grid).length > 0;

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
      <fieldset aria-describedby={described} className="grid gap-2">
        <legend className="font-medium">
          {question.label}
          {required}
        </legend>
        {names.map((choice, at) => (
          <label key={choice.id} className="flex items-center gap-2">
            <input type="radio" name={id} value={choice.id} checked={chosen === choice.id} className="size-5 accent-accent" onChange={() => onChange(choice.id)} />
            <span>
              {`${at + 1}. `}
              {choice.name}
            </span>
          </label>
        ))}
      </fieldset>
    );
  } else if (question.kind === "choices") {
    control = (
      <fieldset aria-describedby={described} className="grid gap-2">
        <legend className="font-medium">
          {question.label}
          {required}
        </legend>
        {names.map((choice) => (
          <label key={choice.id} className="flex items-center gap-2">
            <input type="checkbox" value={choice.id} checked={ticked.includes(choice.id)} className="size-5 accent-accent" onChange={(event) => onChange(event.target.checked ? [...ticked, choice.id] : ticked.filter((item) => item !== choice.id))} />
            {choice.name}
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
  } else if (question.kind === "file") {
    control = (
      <div className="flex flex-col gap-2">
        <label htmlFor={id} className="flex flex-col gap-1">
          {question.label}
          {required}
        </label>
        <input
          id={id}
          type="file"
          className="input"
          disabled={busy}
          aria-describedby={described}
          aria-invalid={error ? true : undefined}
          onChange={(event) => {
            const file = event.target.files?.[0];
            event.target.value = "";
            if (file) onFile(file);
          }}
        />
        {sending ? <p role="status">{sending}</p> : attached && <p role="status">A file is attached. Choose another file to replace it.</p>}
      </div>
    );
  } else {
    control = (
      <label htmlFor={id} className="flex flex-col gap-1">
        {question.label}
        {required}
        {question.kind === "long_text" ? (
          <textarea id={id} className="input min-h-24" aria-describedby={described} aria-invalid={error ? true : undefined} value={typeof value === "string" ? value : ""} onChange={(event) => onChange(event.target.value)} />
        ) : question.kind === "rating" ? (
          <select id={id} className="input" aria-describedby={described} aria-invalid={error ? true : undefined} value={typeof value === "number" ? String(value) : ""} onChange={(event) => onChange(event.target.value === "" ? undefined : Number(event.target.value))}>
            <option value="">Choose a rating</option>
            {[1, 2, 3, 4, 5].map((stars) => (
              <option key={stars} value={stars}>
                {stars}
              </option>
            ))}
          </select>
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
