"use client";

import { notFound } from "next/navigation";
import { type FormEvent, useEffect, useId, useState } from "react";
import { Visit } from "@/components/forms-app/visit";
import { useSession } from "@/components/session";
import { api, ApiError, type FormThanks, type PublicForm, type PublicFormField } from "@/lib/api";
import { useFragmentToken, useIsClient } from "@/lib/fragment-token";

const GONE = "That form does not exist.";
const NO_LINK = "This link does not work. Ask for a new one.";

/** A form that people answer without an account. Its token is in the address after #, which is taken out of the address. */
export default function Form() {
  const ready = useIsClient();
  const { config } = useSession();
  if (!config.tables) notFound();
  return (
    <div className="px-4 py-10">
      <title>{`Form · ${config.app_name}`}</title>
      {ready && <Answer />}
    </div>
  );
}

/** The answer to a form, as the form's cells: a value of each kind, and nothing for an empty field. */
function cellOf(field: PublicFormField, data: FormData): unknown {
  if (field.kind === "checkbox") return data.get(field.id) === "on" ? true : undefined;
  if (field.kind === "choices") {
    const ids = data.getAll(field.id).map(String);
    return ids.length > 0 ? ids : undefined;
  }
  const text = String(data.get(field.id)).trim();
  if (text === "") return undefined;
  return field.kind === "number" || field.kind === "rating" ? Number(text) : text;
}

/** The field a server sentence is about: "{label}: {reason}" or "{label} is required.". */
function fieldOf(fields: PublicFormField[], detail: string) {
  return fields.find((field) => detail.startsWith(`${field.label}:`) || detail === `${field.label} is required.`);
}

function Answer() {
  const token = useFragmentToken();
  const { fail } = useSession();
  const [form, setForm] = useState<PublicForm | null>(null);
  const [failure, setFailure] = useState("");
  const [thanks, setThanks] = useState<string | null>(null);
  const [problem, setProblem] = useState("");
  const [errors, setErrors] = useState<Record<string, string>>({});
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    if (!token) return;
    api<PublicForm>("POST", "/api/forms/show", { token }).then(setForm, (error: ApiError) => setFailure(error.status === 404 ? GONE : fail(error)));
  }, [token, fail]);

  async function send(event: FormEvent<HTMLFormElement>, form: PublicForm) {
    event.preventDefault();
    const data = new FormData(event.currentTarget);
    const cells: Record<string, unknown> = {};
    for (const field of form.fields) {
      const value = cellOf(field, data);
      if (value !== undefined) cells[field.id] = value;
    }
    setBusy(true);
    setProblem("");
    setErrors({});
    try {
      const answer = await api<FormThanks>("POST", "/api/forms/send", { token, cells, trap: String(data.get("trap")) });
      setThanks(answer.thanks || "Thank you. Your answer is in.");
    } catch (error) {
      const detail = fail(error);
      const field = error instanceof ApiError && error.status === 422 ? fieldOf(form.fields, detail) : undefined;
      if (field) {
        setErrors({ [field.id]: detail });
        setProblem("Check the answers marked below.");
      } else {
        setProblem(detail);
      }
    } finally {
      setBusy(false);
    }
  }

  if (thanks !== null) {
    return (
      <>
        <h1>{form?.title}</h1>
        <p role="status" className="mt-6">
          {thanks}
        </p>
      </>
    );
  }
  if (!form) {
    return (
      <>
        <h1>Form</h1>
        {failure || !token ? <p role="alert">{failure || NO_LINK}</p> : <p role="status">Loading</p>}
      </>
    );
  }
  // A form is only loaded with its token, so the token is there by now.
  if (form.design) return <Visit token={token as string} title={form.title} design={form.design} closed={form.closed} />;
  return (
    <>
      <h1 tabIndex={-1}>{form.title}</h1>
      {form.about && <p className="mt-4 whitespace-pre-line">{form.about}</p>}
      <form noValidate aria-label={form.title} className="mt-6 flex max-w-xl flex-col gap-6" onSubmit={(event) => send(event, form)}>
        {form.fields.map((field) => (
          <Question key={field.id} field={field} error={errors[field.id]} />
        ))}
        {/* A field that people and screen readers do not meet. A filled one is a robot, and its answer is kept nowhere. */}
        <div hidden>
          <label>
            Leave this empty
            <input name="trap" tabIndex={-1} autoComplete="off" />
          </label>
        </div>
        {problem && <p role="alert">{problem}</p>}
        <button className="button self-start" disabled={busy}>
          Send the answer
        </button>
      </form>
    </>
  );
}

function Question({ field, error }: { field: PublicFormField; error?: string }) {
  const id = useId();
  const help = field.help ? `${id}-help` : undefined;
  const message = error ? `${id}-error` : undefined;
  const described = [help, message].filter(Boolean).join(" ") || undefined;
  const required = field.required ? " (required)" : "";
  const shared = { name: field.id, id, "aria-describedby": described, "aria-invalid": error ? true : undefined, required: field.required, className: "input" };

  let control;
  if (field.kind === "choices") {
    control = (
      <fieldset aria-describedby={described} className="flex flex-col gap-2">
        <legend className="font-medium">
          {field.label}
          {required}
        </legend>
        {field.choices.map((choice) => (
          <label key={choice.id} className="flex items-center gap-2">
            <input type="checkbox" name={field.id} value={choice.id} className="size-5 accent-accent" />
            {choice.name}
          </label>
        ))}
      </fieldset>
    );
  } else if (field.kind === "checkbox") {
    control = (
      <label className="flex items-center gap-2">
        <input type="checkbox" name={field.id} value="on" id={id} aria-describedby={described} aria-invalid={error ? true : undefined} className="size-5 accent-accent" />
        {field.label}
        {required}
      </label>
    );
  } else {
    control = (
      <label htmlFor={id} className="flex flex-col gap-1">
        {field.label}
        {required}
        {field.kind === "long_text" && <textarea {...shared} className="input min-h-24" />}
        {field.kind === "choice" && (
          <select {...shared}>
            <option value="">Choose one</option>
            {field.choices.map((choice) => (
              <option key={choice.id} value={choice.id}>
                {choice.name}
              </option>
            ))}
          </select>
        )}
        {field.kind === "rating" && (
          <select {...shared}>
            <option value="">Choose a rating</option>
            {[1, 2, 3, 4, 5].map((stars) => (
              <option key={stars} value={stars}>
                {stars}
              </option>
            ))}
          </select>
        )}
        {(field.kind === "text" || field.kind === "url" || field.kind === "email" || field.kind === "phone" || field.kind === "number" || field.kind === "date") && (
          <input {...shared} type={{ text: "text", url: "url", email: "email", phone: "tel", number: "number", date: "date" }[field.kind]} />
        )}
      </label>
    );
  }

  return (
    <div className="flex flex-col gap-1">
      {control}
      {field.help && (
        <p id={help} className="text-sm text-muted">
          {field.help}
        </p>
      )}
      {error && (
        <p id={message} className="fail">
          {error}
        </p>
      )}
    </div>
  );
}
