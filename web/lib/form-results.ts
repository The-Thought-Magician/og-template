import { type FormDesign, type FormQuestionKind, request } from "./api";

// The visitors' own words and the files are counted, never charted: a chart of them says nothing about them.
const COUNTED_ONLY: ReadonlySet<FormQuestionKind> = new Set<FormQuestionKind>(["text", "long_text", "url", "email", "phone", "file"]);

/** True for a kind whose answers are only counted. */
export function countedOnly(kind: FormQuestionKind): boolean {
  return COUNTED_ONLY.has(kind);
}

/** The count of a question whose answers are only counted: the number, and where to read them. */
export function countedWords(answered: number): string {
  if (answered === 0) return "No answers yet.";
  return answered === 1 ? "1 answer. Read it under Single answers." : `${answered} answers. Read them under Single answers.`;
}

/** The words for one group of answers: a choice by its name, an empty cell in words, anything else as it is. */
export function groupWords(key: unknown, names: Record<string, string>): string {
  if (key === null || key === undefined || key === "") return "Left empty";
  const text = String(key);
  // A typed answer such as "constructor" must not find a property of the object.
  return Object.prototype.hasOwnProperty.call(names, text) ? names[text] : text;
}

/** One cell of an answer as words: a choice by its name, a tick as ticked or not, a list joined, a file as a file. */
export function answerWords(value: unknown, names: Record<string, string>): string {
  if (value === null || value === undefined || value === "") return "";
  if (typeof value === "boolean") return value ? "Ticked" : "Not ticked";
  if (Array.isArray(value)) return value.map((item) => answerWords(item, names)).join(", ");
  if (typeof value === "object") return "File";
  return groupWords(value, names);
}

/** A share of the answers as a whole percentage, or 0 when nothing was answered. */
export function percentOf(count: number, whole: number): number {
  return whole === 0 ? 0 : Math.round((count / whole) * 100);
}

/** Downloads the answers of a form's table as CSV, in the zone of this browser. */
export async function downloadAnswers(tableId: string, title: string): Promise<void> {
  const blob = await (await request("POST", `/api/tables/${tableId}/export`, { zone: Intl.DateTimeFormat().resolvedOptions().timeZone })).blob();
  const url = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = url;
  link.download = `${title.replace(/[^\p{L}\p{N} \-_.]/gu, "_")} answers.csv`;
  link.click();
  URL.revokeObjectURL(url);
}

/** The columns of the answers with the words that name them. A grid has one column for each of its rows. */
export function answerColumns(design: FormDesign): { label: string; column: string }[] {
  return design.pages.flatMap((page) =>
    page.questions.flatMap((question) => {
      if (question.kind === "section") return [];
      if (question.kind === "matrix") return question.rows.flatMap((row) => (row.column ? [{ label: `${question.label}: ${row.label}`, column: row.column }] : []));
      return question.column ? [{ label: question.label, column: question.column }] : [];
    }),
  );
}

/** The name of each choice of the form, by its id. */
export function choiceNames(design: FormDesign): Record<string, string> {
  const names: Record<string, string> = {};
  for (const page of design.pages) for (const question of page.questions) for (const choice of question.choices) if (choice.id) names[choice.id] = choice.name;
  return names;
}
