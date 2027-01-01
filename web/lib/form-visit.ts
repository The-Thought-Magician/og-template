import type { FormDesign, FormQuestion } from "./api";
import { reachedKeys } from "./form-logic";

const NUMBERS = ["number", "scale", "rating"];

/** The key of a visitor's half-finished answers: a hash of the token, so the token is not kept as a key. */
export function draftKey(token: string): string {
  let hash = 0x811c9dc5;
  for (const char of token) hash = Math.imul(hash ^ char.charCodeAt(0), 0x01000193) >>> 0;
  return `form-draft-${hash.toString(16)}`;
}

/** The answers kept in this browser, or none when they cannot be read or the browser keeps nothing. */
export function readDraft(token: string): Record<string, unknown> {
  try {
    const text = window.localStorage.getItem(draftKey(token));
    return text ? (JSON.parse(text) as Record<string, unknown>) : {};
  } catch {
    return {};
  }
}

export function writeDraft(token: string, values: Record<string, unknown>) {
  try {
    window.localStorage.setItem(draftKey(token), JSON.stringify(values));
  } catch {
    // The answers are kept only while the browser allows it.
  }
}

export function clearDraft(token: string) {
  try {
    window.localStorage.removeItem(draftKey(token));
  } catch {
    // Nothing was kept, so there is nothing to clear.
  }
}

/** The steps a visitor meets: each reached question alone, or each page with reached questions. */
export function stepsOf(design: FormDesign, values: Record<string, unknown>): FormQuestion[][] {
  const reached = reachedKeys(design.pages, values);
  const pages = design.pages.map((page) => page.questions.filter((question) => reached.has(question.key))).filter((questions) => questions.length > 0);
  return design.step === "page" ? pages : pages.flat().map((question) => [question]);
}

/** Whether a value is no answer: nothing, an empty text, an empty list or an unticked box. */
export function isEmpty(value: unknown): boolean {
  return value === undefined || value === null || value === "" || value === false || (Array.isArray(value) && value.length === 0);
}

/** The words for the question a visitor is on, counting only questions they can still reach. */
export function progressWords(steps: FormQuestion[][], at: number, step: FormDesign["step"]): string {
  if (step === "page") return `Page ${at + 1} of ${steps.length}`;
  const answerable = (questions: FormQuestion[]) => questions.filter((question) => question.kind !== "section").length;
  return `Question ${answerable(steps.slice(0, at + 1).flat())} of ${answerable(steps.flat())}`;
}

/** The sentences for the required questions of a step that have no answer. */
export function problemsOf(step: FormQuestion[], values: Record<string, unknown>): Record<string, string> {
  const errors: Record<string, string> = {};
  for (const question of step) {
    if (question.required && question.kind !== "section" && isEmpty(values[question.key])) errors[question.key] = `${question.label} is required.`;
  }
  return errors;
}

/** The value a question sends for its column, or nothing when it has no answer. */
export function cellFor(question: FormQuestion, raw: unknown): unknown {
  if (question.kind === "section") return undefined;
  if (question.kind === "checkbox") return raw === true ? true : undefined;
  const value = typeof raw === "string" ? raw.trim() : raw;
  if (isEmpty(value)) return undefined;
  if (NUMBERS.includes(question.kind)) return Number(value);
  return value;
}

/** Goes to the address the end page names. Only an https address is ever passed here. */
export function leaveTo(address: string) {
  window.location.assign(address);
}
