"use client";

import { useId } from "react";
import type { FormQuestion } from "@/lib/api";

// Ranking, grid and file questions are not answered on this page yet.
const UNANSWERED: FormQuestion["kind"][] = ["ranking", "matrix", "file"];

const TYPES: Record<string, string> = { text: "text", url: "url", email: "email", phone: "tel", number: "number", date: "date", scale: "number" };

/** One question as a visitor answers it. Errors sit next to the question they are about. */
export function VisitQuestion({ question, value, error, onChange }: { question: FormQuestion; value: unknown; error?: string; onChange: (value: unknown) => void }) {
  const id = useId();
  const described = [question.help ? `${id}-help` : "", error ? `${id}-error` : ""].filter(Boolean).join(" ") || undefined;
  const required = question.required ? " (required)" : "";
  const names = question.choices.flatMap((choice) => (choice.id ? [{ id: choice.id, name: choice.name }] : []));
  const chosen = typeof value === "string" ? value : "";
  const ticked = Array.isArray(value) ? (value as string[]) : [];

  if (question.kind === "section") {
    return (
      <section className="grid gap-2">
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
  } else if (UNANSWERED.includes(question.kind)) {
    control = <p className="text-muted">{question.label} cannot be answered here yet.</p>;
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
    <div className="grid gap-1">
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
