import type { FormDesign, FormPage, FormQuestion, FormQuestionKind, FormRuleOp, FormRuleValue } from "./api";

export const OP_WORDS: Record<FormRuleOp, string> = { is: "is", is_not: "is not", contains: "contains", more: "is more than", less: "is less than" };

/** The kinds that can go to another page: a rule tests one answer of them. */
const NO_LOGIC: FormQuestionKind[] = ["date", "ranking", "matrix", "file", "section"];

export const canHaveLogic = (kind: FormQuestionKind) => !NO_LOGIC.includes(kind);

/** The ways a rule can test the answer to a question of this kind. Empty when it cannot be tested. */
export function opsFor(kind: FormQuestionKind): FormRuleOp[] {
  switch (kind) {
    case "checkbox":
      return ["is"];
    case "choice":
    case "yes_no":
      return ["is", "is_not"];
    case "choices":
      return ["contains"];
    case "scale":
    case "number":
    case "rating":
      return ["is", "is_not", "more", "less"];
    case "text":
    case "long_text":
    case "url":
    case "email":
    case "phone":
      return ["is", "is_not", "contains"];
    default:
      return [];
  }
}

/** The names a choice question's rule can pick. A yes or no question has Yes and No. */
export function namesOf(question: FormQuestion): string[] {
  return question.kind === "yes_no" ? ["Yes", "No"] : question.choices.map((choice) => choice.name);
}

const NUMBERS: FormQuestionKind[] = ["scale", "number", "rating"];

/** The value a new rule starts with for a question of this kind. */
export function startValue(question: FormQuestion): FormRuleValue {
  if (question.kind === "checkbox") return true;
  if (NUMBERS.includes(question.kind)) return 0;
  return namesOf(question)[0] ?? "";
}

/** The value a rule takes from what a control holds: a tick is true or false, a number is a number. */
export function valueFrom(kind: FormQuestionKind, text: string): FormRuleValue {
  if (kind === "checkbox") return text === "true";
  if (NUMBERS.includes(kind)) return text === "" ? 0 : Number(text);
  return text;
}

/** The questions before the one at `at` on page `index`, in the order a visitor meets them. */
export function questionsBefore(design: FormDesign, index: number, at: number): FormQuestion[] {
  return [...design.pages.slice(0, index).flatMap((page) => page.questions), ...design.pages[index].questions.slice(0, at)];
}

/** Where a logic rule can go from page `index`: each later page, then the end of the form. */
export function targetsAfter(design: FormDesign, index: number): { key: string; label: string }[] {
  const later = design.pages.slice(index + 1).map((page, at) => ({ key: page.key, label: page.title ? `Page ${index + at + 2}: ${page.title}` : `Page ${index + at + 2}` }));
  return [...later, { key: "end", label: "The end of the form" }];
}

/** An answer as a rule sees it: a tick, a number, the id of a choice or a text. Null when there is none. */
export type Answer = boolean | number | string | string[] | null;

/**
 * The answer as the rules read it. A value that does not fit its kind is no answer at all. A visitor's answer
 * to a choice is the choice's id, but the rules name a choice by its words, so a choice is read as its name.
 */
export function normal(question: FormQuestion, raw: unknown): Answer {
  if (question.kind === "checkbox") return raw === true;
  if (raw === undefined || raw === null) return null;
  const names = new Map(question.choices.flatMap((choice) => (choice.id ? [[choice.id, choice.name] as const] : [])));
  if (question.kind === "choice" || question.kind === "yes_no") return (typeof raw === "string" ? names.get(raw) : undefined) ?? null;
  if (question.kind === "choices") {
    if (!Array.isArray(raw)) return [];
    return raw.flatMap((item) => {
      const name = typeof item === "string" ? names.get(item) : undefined;
      return name === undefined ? [] : [name];
    });
  }
  if (NUMBERS.includes(question.kind)) {
    const text = String(raw).trim();
    const number = Number(text);
    return text !== "" && Number.isFinite(number) ? number : null;
  }
  return String(raw);
}

/** Whether an answer fits a rule: `is`, `is_not`, `contains`, `more` and `less`, without case. */
export function holds(kind: FormQuestionKind, op: FormRuleOp, rule: FormRuleValue, answer: Answer): boolean {
  if (op === "is_not") return !holds(kind, "is", rule, answer);
  if (op === "is") {
    if (kind === "checkbox") return answer === rule;
    if (answer === null) return false;
    if (typeof answer === "number") return answer === Number(rule);
    return String(answer).toLowerCase() === String(rule).toLowerCase();
  }
  if (answer === null) return false;
  if (op === "contains") {
    if (Array.isArray(answer)) return answer.some((name) => name.toLowerCase() === String(rule).toLowerCase());
    return String(answer).toLowerCase().includes(String(rule).toLowerCase());
  }
  if (typeof answer !== "number") return false;
  return op === "more" ? answer > Number(rule) : answer < Number(rule);
}

/**
 * The questions a visitor reaches, from the answers so far, in the order of the pages. The walk is the one the
 * server makes: a question whose show rule does not hold is skipped, and so is one whose rule names a question
 * that is not reached; after a question the first logic rule that holds sends the walk on.
 */
export function reachedKeys(pages: FormPage[], answers: Record<string, unknown>): Set<string> {
  const flat = pages.flatMap((page, index) => page.questions.map((question) => ({ index, question })));
  const pageOf = new Map(pages.map((page, index) => [page.key, index]));
  const known = new Map<string, { kind: FormQuestionKind; answer: Answer }>();
  const reached = new Set<string>();
  let position = 0;
  while (position < flat.length) {
    const { question } = flat[position];
    const rule = question.show_when;
    if (rule) {
      const source = known.get(rule.question);
      if (!source || !holds(source.kind, rule.op, rule.value, source.answer)) {
        position++;
        continue;
      }
    }
    reached.add(question.key);
    const answer = question.kind === "section" ? null : normal(question, answers[question.key]);
    if (question.kind !== "section") known.set(question.key, { kind: question.kind, answer });
    const goto = question.logic.find((logic) => holds(question.kind, logic.op, logic.value, answer))?.goto;
    if (goto === "end") break;
    if (goto === undefined) {
      position++;
      continue;
    }
    // The server only sends a rule forward; one that points back or nowhere is ignored, so the walk ends.
    const target = pageOf.get(goto) ?? pages.length;
    if (target <= flat[position].index) {
      position++;
      continue;
    }
    position = flat.findIndex((item) => item.index >= target);
    if (position === -1) break;
  }
  return reached;
}
