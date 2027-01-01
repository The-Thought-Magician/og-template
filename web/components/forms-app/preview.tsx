"use client";

import { NUMBERS, NumberRow } from "@/components/forms-app/number-row";
import type { FormPage, FormQuestion } from "@/lib/api";

/** How the page looks to a visitor. Nothing here can be typed in; it shows the layout only. */
export function Preview({ page, button }: { page: FormPage; button: string }) {
  return (
    // The preview keeps its own scroll, so it stays in view beside a long list of questions.
    <section aria-label="How it looks" className="panel min-h-0 min-w-0 overflow-y-auto lg:h-full">
      {page.title && <h3 className="text-lg font-medium">{page.title}</h3>}
      {page.text && <p className="mt-1">{page.text}</p>}
      {page.questions.length === 0 && <p className="mt-4 text-muted">This page is empty.</p>}
      {page.questions.map((question) => (
        <PreviewQuestion key={question.key} question={question} />
      ))}
      <button type="button" className="button mt-6" disabled>
        {button}
      </button>
    </section>
  );
}

function PreviewQuestion({ question }: { question: FormQuestion }) {
  if (question.kind === "section") {
    return (
      <div className="mt-6">
        <h4 className="font-medium">{question.label}</h4>
        {question.help && <p>{question.help}</p>}
      </div>
    );
  }
  return (
    <fieldset className="mt-6 grid gap-2">
      <legend className="font-medium">
        {question.label}
        {question.required ? " (required)" : ""}
      </legend>
      {question.help && <p className="text-muted">{question.help}</p>}
      <Answer question={question} />
    </fieldset>
  );
}

/** The control a visitor would see for the kind of question, with the choices it has. */
function Answer({ question }: { question: FormQuestion }) {
  const names = question.choices.map((choice) => choice.name);
  switch (question.kind) {
    case "long_text":
      return <textarea className="input" rows={3} disabled aria-label={question.label} />;
    case "choice":
    case "yes_no":
      return <Options names={question.kind === "yes_no" ? ["Yes", "No"] : names} type="radio" label={question.label} />;
    case "choices":
      return <Options names={names} type="checkbox" label={question.label} />;
    case "ranking":
      return <ol className="list-decimal pl-6">{names.map((name) => <li key={name}>{name}</li>)}</ol>;
    case "matrix":
      return (
        <div className="grid gap-2">
          {question.rows.map((row) => (
            <Options key={row.label} names={names} type="radio" label={row.label} />
          ))}
        </div>
      );
    case "checkbox":
      return <label className="flex items-center gap-2"><input type="checkbox" disabled />{question.label}</label>;
    case "file":
      return <input type="file" className="input" disabled aria-label={question.label} />;
    case "scale":
    case "rating": {
      const { from, to } = NUMBERS[question.kind];
      return <NumberRow name={question.label} from={from} to={to} disabled />;
    }
    default:
      return <input type={INPUT_TYPES[question.kind] ?? "text"} className="input" disabled aria-label={question.label} />;
  }
}

const INPUT_TYPES: Partial<Record<FormQuestion["kind"], string>> = { email: "email", url: "url", phone: "tel", number: "number", date: "date" };

function Options({ names, type, label }: { names: string[]; type: "radio" | "checkbox"; label: string }) {
  return (
    <ul className="grid gap-1" aria-label={label}>
      {names.map((name) => (
        <li key={name}>
          <label className="flex items-center gap-2">
            <input type={type} disabled name={label} />
            {name}
          </label>
        </li>
      ))}
    </ul>
  );
}
