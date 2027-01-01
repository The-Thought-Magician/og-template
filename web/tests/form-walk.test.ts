import type { FormPage, FormQuestion, FormQuestionKind } from "@/lib/api";
import { holds, normal, reachedKeys } from "@/lib/form-logic";
import { describe, expect, test } from "vitest";

const q = (key: string, kind: FormQuestionKind, extra: Partial<FormQuestion> = {}): FormQuestion => ({
  key,
  kind,
  label: key,
  help: "",
  required: false,
  column: key,
  choices: [],
  rows: [],
  show_when: null,
  logic: [],
  ...extra,
});
const page = (key: string, ...questions: FormQuestion[]): FormPage => ({ key, title: "", text: "", questions });
const choices = (...ids: string[]) => ids.map((id) => ({ id, name: id.toUpperCase(), colour: "blue" }));

describe("what a visitor's answer means to a rule", () => {
  test("a tick is yes or no, a choice its id, a number a number, and an empty answer none", () => {
    const tick = q("tick", "checkbox");
    expect(normal(tick, true)).toBe(true);
    expect(normal(tick, undefined)).toBe(false);
    const pick = q("pick", "choice", { choices: choices("a") });
    expect(normal(pick, undefined)).toBeNull();
    expect(normal(pick, "a")).toBe("A");
    expect(normal(pick, "zz")).toBeNull();
    expect(normal(pick, 12)).toBeNull();
    const many = q("many", "choices", { choices: choices("a", "b") });
    expect(normal(many, "a")).toEqual([]);
    expect(normal(many, ["a", "zz", 3])).toEqual(["A"]);
    expect(normal(q("scale", "scale"), "7")).toBe(7);
    expect(normal(q("scale", "scale"), "soon")).toBeNull();
    expect(normal(q("scale", "scale"), "  ")).toBeNull();
    expect(normal(q("text", "text"), 12)).toBe("12");
  });

  test("a rule holds for the answers it names, without case", () => {
    expect(holds("checkbox", "is", true, true)).toBe(true);
    expect(holds("checkbox", "is", false, true)).toBe(false);
    expect(holds("text", "is", "Ada", null)).toBe(false);
    expect(holds("choice", "is", "a", "a")).toBe(true);
    expect(holds("choice", "is_not", "a", null)).toBe(true);
    expect(holds("text", "is", "ADA", "ada")).toBe(true);
    expect(holds("scale", "is", 7, 7)).toBe(true);
    expect(holds("choices", "contains", "a", ["a", "b"])).toBe(true);
    expect(holds("choices", "contains", "c", [])).toBe(false);
    expect(holds("text", "contains", "ell", "Hello")).toBe(true);
    expect(holds("text", "contains", "x", null)).toBe(false);
    expect(holds("scale", "more", 5, 6)).toBe(true);
    expect(holds("scale", "less", 5, 6)).toBe(false);
    expect(holds("scale", "more", 5, null)).toBe(false);
    expect(holds("text", "more", 5, "six")).toBe(false);
  });
});

describe("the questions a visitor reaches", () => {
  test("a question whose show rule does not hold is not reached, nor one that rests on it", () => {
    const hidden = q("hidden", "text", { show_when: { question: "never", op: "is", value: "x" } });
    const asked = q("asked", "text");
    expect([...reachedKeys([page("a", hidden), page("b", asked)], {})]).toEqual(["asked"]);
  });

  test("a show rule on a reached question that does not hold hides the question", () => {
    const source = q("source", "choice", { choices: choices("x", "y") });
    const shown = q("shown", "text", { show_when: { question: "source", op: "is", value: "x" } });
    expect([...reachedKeys([page("a", source, shown)], { source: "y" })]).toEqual(["source"]);
    expect([...reachedKeys([page("a", source, shown)], { source: "x" })]).toEqual(["source", "shown"]);
  });

  test("a rule names a choice by its words, and the answer is the choice's id", () => {
    const pick = q("pick", "choice", { choices: choices("b") });
    const shown = q("shown", "text", { show_when: { question: "pick", op: "is", value: "B" } });
    expect([...reachedKeys([page("a", pick, shown)], { pick: "b" })]).toEqual(["pick", "shown"]);
    expect([...reachedKeys([page("a", pick, shown)], { pick: "zz" })]).toEqual(["pick"]);
  });

  test("a choice without an id never matches an answer", () => {
    const nameless = q("pick", "choice", { choices: [{ name: "Red", colour: "blue" }] });
    expect(normal(nameless, "")).toBeNull();
  });

  test("a logic rule sends the walk forward to a page, and the end ends it", () => {
    const go = q("go", "choice", { choices: choices("y"), logic: [{ op: "is", value: "y", goto: "c" }] });
    const skipped = q("skipped", "text");
    const kept = q("kept", "text", { logic: [{ op: "is", value: "x", goto: "end" }] });
    const after = q("after", "text");
    const pages = [page("a", go), page("b", skipped), page("c", kept), page("d", after)];
    expect([...reachedKeys(pages, { go: "y" })]).toEqual(["go", "kept", "after"]);
    expect([...reachedKeys(pages, { kept: "x" })]).toEqual(["go", "skipped", "kept"]);
    expect([...reachedKeys(pages, { go: "y", kept: "x" })]).toEqual(["go", "kept"]);
  });

  test("a rule to a page that does not exist ends the form", () => {
    const go = q("go", "text", { logic: [{ op: "is", value: "x", goto: "nowhere" }] });
    expect([...reachedKeys([page("a", go), page("b", q("after", "text"))], { go: "x" })]).toEqual(["go"]);
  });

  test("a jump past the last page ends the form", () => {
    const go = q("go", "text", { logic: [{ op: "is", value: "x", goto: "d" }] });
    expect([...reachedKeys([page("a", go), page("b", q("b", "text")), page("d", q("d", "text"))], { go: "x" })]).toEqual(["go", "d"]);
    const late = q("late", "text", { logic: [{ op: "is", value: "x", goto: "a" }] });
    expect([...reachedKeys([page("a", late), page("b", q("b", "text"))], { late: "x" })]).toEqual(["late", "b"]);
  });

  test("a section is reached, has no answer, and is never a source", () => {
    const sec = q("sec", "section");
    const after = q("after", "text", { show_when: { question: "sec", op: "is", value: "x" } });
    expect([...reachedKeys([page("a", sec, after)], {})]).toEqual(["sec"]);
  });
});
