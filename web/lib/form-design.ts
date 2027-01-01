import type { FormClosedBy, FormDesign, FormQuestionKind } from "./api";

export const CLOSED_WORDS: Record<FormClosedBy, string> = {
  hand: "Closed by hand",
  time: "Closed for now, by its dates",
  number: "Closed, the answer limit is reached",
};

/** Open, or why the form takes no answers now, in plain words. */
export function stateWords(form: { closed_by: FormClosedBy | null }): string {
  return form.closed_by ? CLOSED_WORDS[form.closed_by] : "Open";
}

export const KIND_WORDS: Record<FormQuestionKind, string> = {
  text: "Short text",
  long_text: "Long text",
  url: "Web address",
  email: "Email",
  phone: "Phone number",
  number: "Number",
  checkbox: "Tick box",
  date: "Date",
  choice: "One choice",
  choices: "Many choices",
  rating: "Stars",
  yes_no: "Yes or no",
  scale: "Scale from 0 to 10",
  ranking: "Ranking",
  matrix: "Grid of choices",
  section: "Section title",
  file: "File",
};

/** The kinds that take a list of choices when they are added. */
export const LIST_KINDS: FormQuestionKind[] = ["choice", "choices", "ranking", "matrix"];

/** A form with one empty page and the plain settings, as a new form starts. */
export function blankDesign(): FormDesign {
  return {
    pages: [{ key: "page-1", title: "", text: "", questions: [] }],
    step: "question",
    colour: "blue",
    cover: "",
    button: "Send",
    end: { title: "Thank you", text: "" },
    go_to: null,
    opens_at: null,
    closes_at: null,
    most_answers: null,
    one_answer_an_email: false,
    closed_text: "This form is closed.",
    quiz: false,
    quiz_answers: false,
    embed_sites: [],
  };
}

/**
 * A key the server accepts, made from words: lower case, letters and digits joined by hyphens, and not
 * one of the taken keys. A repeat gets "-2", "-3" and so on.
 */
export function keyOf(words: string, taken: string[]): string {
  const base = words.toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-+/, "").slice(0, 36).replace(/-+$/, "") || "item";
  let key = base;
  for (let n = 2; taken.includes(key); n++) key = `${base}-${n}`;
  return key;
}
