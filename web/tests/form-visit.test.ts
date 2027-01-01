import type { FormDesign, FormQuestion } from "@/lib/api";
import { blankDesign } from "@/lib/form-design";
import { cellFor, cellsFor, clearDraft, draftKey, filesOf, isAnswered, isEmpty, problemsOf, progressWords, readDraft, stepsOf, writeDraft } from "@/lib/form-visit";
import { afterEach, describe, expect, test, vi } from "vitest";

const q = (key: string, kind: FormQuestion["kind"] = "text", extra: Partial<FormQuestion> = {}): FormQuestion => ({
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
const design = (step: FormDesign["step"]): FormDesign => ({
  ...blankDesign(),
  step,
  pages: [
    { key: "a", title: "", text: "", questions: [q("name"), q("sec", "section")] },
    { key: "b", title: "", text: "", questions: [q("hidden", "text", { show_when: { question: "name", op: "is", value: "x" } })] },
    { key: "c", title: "", text: "", questions: [q("mail", "email")] },
  ],
});

afterEach(() => {
  vi.restoreAllMocks();
  window.localStorage.clear();
});

describe("the key and the half-finished answers", () => {
  test("the key is a hash of the token, the same for the same token", () => {
    expect(draftKey("abc")).toBe(draftKey("abc"));
    expect(draftKey("abc")).not.toBe(draftKey("abd"));
    expect(draftKey("abc")).toMatch(/^form-draft-[0-9a-f]+$/);
    expect(draftKey("abc")).not.toContain("abc");
  });

  test("answers are kept, read back, and cleared", () => {
    expect(readDraft("t")).toEqual({});
    writeDraft("t", { name: "Ada" });
    expect(readDraft("t")).toEqual({ name: "Ada" });
    clearDraft("t");
    expect(readDraft("t")).toEqual({});
  });

  test("a browser that keeps nothing or has unreadable answers does not fail", () => {
    window.localStorage.setItem(draftKey("bad"), "{not json");
    expect(readDraft("bad")).toEqual({});
    vi.spyOn(Storage.prototype, "setItem").mockImplementation(() => {
      throw new Error("refused");
    });
    expect(() => writeDraft("t", { a: 1 })).not.toThrow();
    vi.spyOn(Storage.prototype, "removeItem").mockImplementation(() => {
      throw new Error("refused");
    });
    expect(() => clearDraft("t")).not.toThrow();
    vi.spyOn(Storage.prototype, "getItem").mockImplementation(() => {
      throw new Error("refused");
    });
    expect(readDraft("t")).toEqual({});
  });
});

describe("the steps a visitor meets", () => {
  test("one question at a time, skipping the ones not reached", () => {
    expect(stepsOf(design("question"), {}).map((step) => step.map((item) => item.key))).toEqual([["name"], ["sec"], ["mail"]]);
    expect(stepsOf(design("question"), { name: "x" }).map((step) => step.map((item) => item.key))).toEqual([["name"], ["sec"], ["hidden"], ["mail"]]);
  });

  test("one page at a time, each page with the questions reached on it", () => {
    expect(stepsOf(design("page"), {}).map((step) => step.map((item) => item.key))).toEqual([["name", "sec"], ["mail"]]);
  });

  test("the words count only the questions that are not sections", () => {
    const steps = stepsOf(design("question"), {});
    expect(progressWords(steps, 0, "question")).toBe("Question 1 of 2");
    expect(progressWords(steps, 2, "question")).toBe("Question 2 of 2");
    expect(progressWords([[{ ...q("sec", "section") }], [q("a")]], 0, "question")).toBe("");
    expect(progressWords(stepsOf(design("page"), {}), 1, "page")).toBe("Page 2 of 2");
  });

  test("a required question with no answer says so; an answer does not", () => {
    const step = [q("name", "text", { required: true, label: "Your name" }), q("tick", "checkbox", { required: true, label: "Agree" }), q("sec", "section", { required: true })];
    expect(problemsOf(step, {})).toEqual({ name: "Your name is required.", tick: "Agree is required." });
    expect(problemsOf(step, { name: "Ada", tick: true })).toEqual({});
  });

  test("an answer is empty when nothing is in it", () => {
    for (const value of [undefined, null, "", false, []]) expect(isEmpty(value)).toBe(true);
    for (const value of ["a", 0, true, ["a"]]) expect(isEmpty(value)).toBe(false);
  });
});

describe("what a visitor sends for a column", () => {
  test("a section sends nothing, a tick sends true or nothing", () => {
    expect(cellFor(q("sec", "section"), "x")).toBeUndefined();
    expect(cellFor(q("tick", "checkbox"), true)).toBe(true);
    expect(cellFor(q("tick", "checkbox"), false)).toBeUndefined();
  });

  test("text is trimmed, an empty answer sends nothing, a number is a number", () => {
    expect(cellFor(q("name"), "  Ada ")).toBe("Ada");
    expect(cellFor(q("name"), "   ")).toBeUndefined();
    expect(cellFor(q("score", "scale"), "7")).toBe(7);
    expect(cellFor(q("pick", "choices"), ["a", "b"])).toEqual(["a", "b"]);
    expect(cellFor(q("pick", "choices"), [])).toBeUndefined();
  });
});

describe("a grid and a file in a visit", () => {
  const grid = q("grid", "matrix", { column: null, rows: [{ label: "Food", column: "c-food" }, { label: "Rent", column: "c-rent" }], required: true });

  test("a grid is answered when every row has a choice, and sends one cell for each row", () => {
    expect(isAnswered(grid, undefined)).toBe(false);
    expect(isAnswered(grid, { "c-food": "a" })).toBe(false);
    expect(isAnswered(grid, { "c-food": "a", "c-rent": "b" })).toBe(true);
    expect(cellsFor(grid, { "c-food": "a", "c-rent": "" })).toEqual([["c-food", "a"]]);
    expect(cellsFor(grid, "not a grid")).toEqual([]);
    expect(cellsFor(grid, null)).toEqual([]);
    expect(problemsOf([grid], {})).toEqual({ grid: "grid is required." });
    expect(problemsOf([grid], { grid: { "c-food": "a", "c-rent": "b" } })).toEqual({});
  });

  test("a row with no column can never be answered, and sends nothing", () => {
    const loose = q("loose", "matrix", { column: null, rows: [{ label: "Only" }] });
    expect(isAnswered(loose, { "": "x" })).toBe(false);
    expect(cellsFor(loose, { "": "x" })).toEqual([]);
  });

  test("a ranking sends its value as it is, and a question with no column sends nothing", () => {
    expect(cellsFor(q("rank", "ranking", { column: "c-rank" }), ["b", "a"])).toEqual([["c-rank", ["b", "a"]]]);
    expect(cellsFor(q("rank", "ranking", { column: "c-rank" }), [])).toEqual([]);
    expect(cellsFor(q("say", "text", { column: null }), "hi")).toEqual([]);
    expect(cellsFor(q("part", "section"), "x")).toEqual([]);
  });

  test("a file question sends the id and secret of every file it holds, and nothing when it holds none", () => {
    const file = q("file", "file", { column: "c-file" });
    const held = [
      { id: "f1", secret: "s1", name: "cv.pdf" },
      { id: "f2", secret: "s2", name: "letter.docx" },
    ];
    expect(cellsFor(file, held)).toEqual([["c-file", [{ id: "f1", secret: "s1" }, { id: "f2", secret: "s2" }]]]);
    expect(cellsFor(file, [])).toEqual([]);
    expect(cellsFor(file, undefined)).toEqual([]);
    expect(filesOf({ id: "f1" })).toEqual([]);
    expect(filesOf(held)).toEqual(held);
  });
});
