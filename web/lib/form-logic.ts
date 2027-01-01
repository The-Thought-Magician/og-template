import type { FormDesign, FormQuestion, FormQuestionKind, FormRuleOp, FormRuleValue } from "./api";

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
