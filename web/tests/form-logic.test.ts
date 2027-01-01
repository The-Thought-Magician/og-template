import type { FormDesign, FormQuestionKind } from "@/lib/api";
import { blankDesign, newQuestion } from "@/lib/form-design";
import { canHaveLogic, namesOf, opsFor, questionsBefore, startValue, targetsAfter, valueFrom } from "@/lib/form-logic";
import { describe, expect, test } from "vitest";

const kinds: FormQuestionKind[] = ["text", "long_text", "url", "email", "phone", "number", "checkbox", "date", "choice", "choices", "rating", "yes_no", "scale", "ranking", "matrix", "section", "file"];

describe("what a rule can test", () => {
  test("each kind has its own ways to be tested", () => {
    expect(opsFor("checkbox")).toEqual(["is"]);
    expect(opsFor("choice")).toEqual(["is", "is_not"]);
    expect(opsFor("yes_no")).toEqual(["is", "is_not"]);
    expect(opsFor("choices")).toEqual(["contains"]);
    expect(opsFor("scale")).toEqual(["is", "is_not", "more", "less"]);
    expect(opsFor("number")).toEqual(["is", "is_not", "more", "less"]);
    expect(opsFor("rating")).toEqual(["is", "is_not", "more", "less"]);
    expect(opsFor("text")).toEqual(["is", "is_not", "contains"]);
    expect(opsFor("long_text")).toEqual(["is", "is_not", "contains"]);
    expect(opsFor("url")).toEqual(["is", "is_not", "contains"]);
    expect(opsFor("email")).toEqual(["is", "is_not", "contains"]);
    expect(opsFor("phone")).toEqual(["is", "is_not", "contains"]);
    expect(opsFor("date")).toEqual([]);
  });

  test("a date, ranking, grid, file or section has no logic", () => {
    for (const kind of kinds) expect(canHaveLogic(kind)).toBe(!["date", "ranking", "matrix", "file", "section"].includes(kind));
  });
});

describe("the names and the starting value of a rule", () => {
  test("a yes or no question is answered Yes or No", () => {
    expect(namesOf(newQuestion("yes_no", "Ok?", []))).toEqual(["Yes", "No"]);
    expect(namesOf({ ...newQuestion("choice", "Pick", []), choices: [{ name: "Red", colour: "blue" }] })).toEqual(["Red"]);
  });

  test("a new rule starts with a sensible value for the kind", () => {
    expect(startValue(newQuestion("checkbox", "Ok", []))).toBe(true);
    expect(startValue(newQuestion("scale", "Score", []))).toBe(0);
    expect(startValue(newQuestion("rating", "Stars", []))).toBe(0);
    expect(startValue(newQuestion("yes_no", "Ok?", []))).toBe("Yes");
    expect(startValue(newQuestion("text", "Name", []))).toBe("");
  });

  test("a control's text becomes the value the kind needs", () => {
    expect(valueFrom("checkbox", "true")).toBe(true);
    expect(valueFrom("checkbox", "false")).toBe(false);
    expect(valueFrom("number", "12")).toBe(12);
    expect(valueFrom("number", "")).toBe(0);
    expect(valueFrom("text", "Red")).toBe("Red");
  });
});

describe("the questions and pages a rule can name", () => {
  const design: FormDesign = {
    ...blankDesign(),
    pages: [
      { key: "one", title: "", text: "", questions: [newQuestion("text", "A", []), newQuestion("text", "B", [])] },
      { key: "two", title: "Second", text: "", questions: [newQuestion("text", "C", [])] },
      { key: "three", title: "", text: "", questions: [] },
    ],
  };

  test("a show rule can name the questions before it, on any page", () => {
    expect(questionsBefore(design, 0, 0)).toEqual([]);
    expect(questionsBefore(design, 0, 1).map((item) => item.label)).toEqual(["A"]);
    expect(questionsBefore(design, 1, 0).map((item) => item.label)).toEqual(["A", "B"]);
  });

  test("a rule goes to a later page or to the end", () => {
    expect(targetsAfter(design, 0)).toEqual([
      { key: "two", label: "Page 2: Second" },
      { key: "three", label: "Page 3" },
      { key: "end", label: "The end of the form" },
    ]);
    expect(targetsAfter(design, 2)).toEqual([{ key: "end", label: "The end of the form" }]);
  });
});
