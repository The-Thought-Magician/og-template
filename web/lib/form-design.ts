import type { FormClosedBy, FormDesign, FormPage, FormQuestion, FormQuestionKind } from "./api";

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

/** Every key the design uses, pages and questions alike: a key is used once. */
export function keysTaken(design: FormDesign): string[] {
  return design.pages.flatMap((page) => [page.key, ...page.questions.map((question) => question.key)]);
}

/** A question the person has just named. Its column is made by the server on save. */
export function newQuestion(kind: FormQuestionKind, label: string, taken: string[]): FormQuestion {
  return {
    key: keyOf(label, taken),
    kind,
    label,
    help: "",
    required: false,
    column: null,
    choices: LIST_KINDS.includes(kind) ? [{ name: "Option 1", colour: "blue" }] : [],
    rows: kind === "matrix" ? [{ label: "Row 1" }] : [],
    show_when: null,
    logic: [],
  };
}

function changePage(design: FormDesign, index: number, change: (page: FormPage) => FormPage): FormDesign {
  return { ...design, pages: design.pages.map((page, at) => (at === index ? change(page) : page)) };
}

export function addPage(design: FormDesign): FormDesign {
  const key = keyOf(`page ${design.pages.length + 1}`, keysTaken(design));
  return { ...design, pages: [...design.pages, { key, title: "", text: "", questions: [] }] };
}

/** Takes a page out. The caller keeps the last page and empty pages only. */
export function removePage(design: FormDesign, index: number): FormDesign {
  return { ...design, pages: design.pages.filter((_, at) => at !== index) };
}

export function editPage(design: FormDesign, index: number, change: Partial<Pick<FormPage, "title" | "text">>): FormDesign {
  return changePage(design, index, (page) => ({ ...page, ...change }));
}

export function addQuestion(design: FormDesign, index: number, question: FormQuestion): FormDesign {
  return changePage(design, index, (page) => ({ ...page, questions: [...page.questions, question] }));
}

export function replaceQuestion(design: FormDesign, index: number, at: number, question: FormQuestion): FormDesign {
  return changePage(design, index, (page) => ({ ...page, questions: page.questions.map((item, i) => (i === at ? question : item)) }));
}

export function removeQuestion(design: FormDesign, index: number, at: number): FormDesign {
  return changePage(design, index, (page) => ({ ...page, questions: page.questions.filter((_, i) => i !== at) }));
}

/** Moves a question to the place of another on its page, as a drag does. A place past either end changes nothing. */
export function placeQuestion(design: FormDesign, index: number, from: number, to: number): FormDesign {
  const questions = design.pages[index].questions;
  if (from === to || to < 0 || to >= questions.length) return design;
  const next = [...questions];
  const [moved] = next.splice(from, 1);
  next.splice(to, 0, moved);
  return changePage(design, index, (page) => ({ ...page, questions: next }));
}

/** Moves a question up (-1) or down (+1) on its page. A move past either end changes nothing. */
export function moveQuestion(design: FormDesign, index: number, at: number, delta: number): FormDesign {
  return placeQuestion(design, index, at, at + delta);
}

/** Moves a question to the end of another page. */
export function moveQuestionToPage(design: FormDesign, from: number, at: number, to: number): FormDesign {
  const question = design.pages[from].questions[at];
  return changePage(removeQuestion(design, from, at), to, (page) => ({ ...page, questions: [...page.questions, question] }));
}

/** What is wrong with a question as it is being saved, in words, or null when it can be saved. */
export function problemWith(question: FormQuestion): string | null {
  if (question.label.trim() === "") return "Give it a title.";
  if (LIST_KINDS.includes(question.kind)) {
    if (question.choices.length === 0) return "Add at least one choice.";
    if (question.choices.some((choice) => choice.name.trim() === "")) return "Every choice needs a name.";
    const names = question.choices.map((choice) => choice.name.trim().toLowerCase());
    if (new Set(names).size !== names.length) return "Two choices have the same name.";
  }
  if (question.kind === "matrix") {
    if (question.rows.length === 0) return "Add at least one row.";
    if (question.rows.some((row) => row.label.trim() === "")) return "Every row needs a name.";
  }
  return null;
}

/** A time as a local "YYYY-MM-DDTHH:mm" for a time input, or "" when there is none. */
export function localTime(iso: string | null): string {
  if (!iso) return "";
  const at = new Date(iso);
  const pad = (value: number) => String(value).padStart(2, "0");
  return `${at.getFullYear()}-${pad(at.getMonth() + 1)}-${pad(at.getDate())}T${pad(at.getHours())}:${pad(at.getMinutes())}`;
}

/** The time a time input holds, as an ISO time with its zone, or null when it is empty. */
export function isoTime(local: string): string | null {
  return local === "" ? null : new Date(local).toISOString();
}

const SITE = /^https:\/\/[a-z0-9.-]+(:\d{1,5})?$/i;

/** A site that may show the form in a frame: https, a name, and a port if any. */
export const isSite = (site: string) => SITE.test(site);

/** What is wrong with the settings of a design, in words, or null when they can be saved. */
export function settingsProblem(design: FormDesign): string | null {
  if (design.button.trim() === "") return "The button needs words.";
  if (design.go_to !== null && !design.go_to.startsWith("https://")) return "The address to go to must start with https://.";
  if (design.opens_at && design.closes_at && new Date(design.closes_at) <= new Date(design.opens_at)) return "The form must close after it opens.";
  if (design.most_answers !== null && (design.most_answers < 1 || design.most_answers > 1000000)) return "Most answers is a number from 1 to 1,000,000.";
  if (design.embed_sites.some((site) => !isSite(site))) return "Each site must look like https://example.com.";
  return null;
}

/** The key of the design kept for a form while its changes are not saved, in this browser's session. */
const unsavedKey = (id: string) => `form-unsaved-${id}`;

/** The design kept for a form, when it is not the saved one; otherwise none. */
export function unsavedDesign(id: string, saved: FormDesign): FormDesign | null {
  try {
    const text = window.sessionStorage.getItem(unsavedKey(id));
    if (!text) return null;
    const kept = JSON.parse(text) as FormDesign;
    return JSON.stringify(kept) === JSON.stringify(saved) ? null : kept;
  } catch {
    return null;
  }
}

/** Keeps the design of a form whose changes are not saved, so that going Back does not lose them. */
export function keepUnsaved(id: string, design: FormDesign) {
  try {
    window.sessionStorage.setItem(unsavedKey(id), JSON.stringify(design));
  } catch {
    // The changes are kept only while the browser allows it.
  }
}

/** Forgets the kept design of a form, once it is saved or its changes are thrown away. */
export function dropUnsaved(id: string) {
  try {
    window.sessionStorage.removeItem(unsavedKey(id));
  } catch {
    // Nothing was kept, so there is nothing to forget.
  }
}
