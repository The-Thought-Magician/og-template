import type { FormDesign, FormQuestion } from "./api";
import { reachedKeys } from "./form-logic";

const NUMBERS = ["number", "scale", "rating"];

/** The most files one file question takes. */
export const FILES_PER_QUESTION = 5;

/** A file a visitor sent to a file question: the id and secret that the answer names, and the name to show. */
export type SentFile = { id: string; secret: string; name: string };

/** The files a file question holds, in the order they were sent. */
export function filesOf(raw: unknown): SentFile[] {
  return Array.isArray(raw) ? (raw as SentFile[]) : [];
}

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

/** The words for the question a visitor is on, counting only questions they can still reach. A heading alone has none. */
export function progressWords(steps: FormQuestion[][], at: number, step: FormDesign["step"]): string {
  if (step === "page") return `Page ${at + 1} of ${steps.length}`;
  const answerable = (questions: FormQuestion[]) => questions.filter((question) => question.kind !== "section").length;
  if (answerable(steps[at]) === 0) return "";
  return `Question ${answerable(steps.slice(0, at + 1).flat())} of ${answerable(steps.flat())}`;
}

/** A grid's answer is one choice for each row, keyed by the row's column. */
export function gridOf(raw: unknown): Record<string, unknown> {
  return typeof raw === "object" && raw !== null ? (raw as Record<string, unknown>) : {};
}

/** Whether a question has its answer: every row of a grid, or the one value of any other kind. */
export function isAnswered(question: FormQuestion, raw: unknown): boolean {
  if (question.kind !== "matrix") return !isEmpty(raw);
  const grid = gridOf(raw);
  return question.rows.every((row) => typeof row.column === "string" && !isEmpty(grid[row.column]));
}

/** The sentences for the required questions of a step that have no answer. */
export function problemsOf(step: FormQuestion[], values: Record<string, unknown>): Record<string, string> {
  const errors: Record<string, string> = {};
  for (const question of step) {
    if (question.required && question.kind !== "section" && !isAnswered(question, values[question.key])) errors[question.key] = `${question.label} is required.`;
  }
  return errors;
}

/** The value a question sends for its column, or nothing when it has no answer. */
export function cellFor(question: FormQuestion, raw: unknown): unknown {
  if (question.kind === "section") return undefined;
  if (question.kind === "checkbox") return raw === true ? true : undefined;
  if (question.kind === "file") {
    const files = filesOf(raw).map(({ id, secret }) => ({ id, secret }));
    return files.length > 0 ? files : undefined;
  }
  const value = typeof raw === "string" ? raw.trim() : raw;
  if (isEmpty(value)) return undefined;
  if (NUMBERS.includes(question.kind)) return Number(value);
  return value;
}

/** The cells a question sends: one for its column, or one for each row of a grid. Nothing when it has no answer. */
export function cellsFor(question: FormQuestion, raw: unknown): [string, unknown][] {
  if (question.kind === "matrix") {
    const grid = gridOf(raw);
    return question.rows.flatMap((row) => (row.column && !isEmpty(grid[row.column]) ? [[row.column, grid[row.column]] as [string, unknown]] : []));
  }
  const cell = cellFor(question, raw);
  return question.column && cell !== undefined ? [[question.column, cell]] : [];
}

/** Goes to the address the end page names. Only an https address is ever passed here. */
export function leaveTo(address: string) {
  window.location.assign(address);
}
