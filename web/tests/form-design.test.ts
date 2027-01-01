import { describe, expect, test } from "vitest";
import type { FormDesign } from "@/lib/api";
import { addPage, addQuestion, blankDesign, editPage, keyOf, keysTaken, moveQuestion, moveQuestionToPage, newQuestion, problemWith, removePage, removeQuestion, replaceQuestion, stateWords } from "@/lib/form-design";

describe("form words", () => {
  test("an open form says so, and a closed one says why", () => {
    expect(stateWords({ closed_by: null })).toBe("Open");
    expect(stateWords({ closed_by: "hand" })).toBe("Closed by hand");
    expect(stateWords({ closed_by: "time" })).toBe("Closed for now, by its dates");
    expect(stateWords({ closed_by: "number" })).toBe("Closed, the answer limit is reached");
  });
});

describe("a blank design", () => {
  test("has one empty page and the plain settings", () => {
    const design = blankDesign();
    expect(design.pages).toEqual([{ key: "page-1", title: "", text: "", questions: [] }]);
    expect(design.step).toBe("question");
    expect(design.end.title).toBe("Thank you");
    expect(design.embed_sites).toEqual([]);
  });
});

describe("keys from words", () => {
  test("lower case letters and digits, joined by hyphens", () => {
    expect(keyOf("Your  Name!", [])).toBe("your-name");
    expect(keyOf("-- 2 cats --", [])).toBe("2-cats");
  });

  test("a key already taken gets a number", () => {
    expect(keyOf("Name", ["name"])).toBe("name-2");
    expect(keyOf("Name", ["name", "name-2"])).toBe("name-3");
  });

  test("words with no letter or digit become item", () => {
    expect(keyOf("???", [])).toBe("item");
  });

  test("a long key is cut and never ends in a hyphen", () => {
    const key = keyOf(`${"a".repeat(35)} b`, []);
    expect(key).toBe("a".repeat(35));
    expect(keyOf(`${"a".repeat(35)} b`, [key])).toBe(`${"a".repeat(35)}-2`);
  });
});

describe("editing the pages and questions of a design", () => {
  const question = (key: string, label = key) => ({ ...newQuestion("text", label, []), key });
  const two = (): FormDesign => ({
    ...blankDesign(),
    pages: [
      { key: "one", title: "", text: "", questions: [question("a"), question("b")] },
      { key: "two", title: "", text: "", questions: [question("c")] },
    ],
  });

  test("a new question has its words, no column yet, and its choices when the kind takes them", () => {
    expect(newQuestion("text", "Your name", [])).toMatchObject({ key: "your-name", kind: "text", label: "Your name", column: null, choices: [], rows: [] });
    expect(newQuestion("choice", "Pick", ["pick"])).toMatchObject({ key: "pick-2", choices: [{ name: "Option 1", colour: "blue" }] });
    expect(newQuestion("matrix", "Grid", [])).toMatchObject({ rows: [{ label: "Row 1" }], choices: [{ name: "Option 1", colour: "blue" }] });
    expect(newQuestion("yes_no", "Yes?", [])).toMatchObject({ choices: [] });
  });

  test("the keys of pages and questions are all taken", () => {
    expect(keysTaken(two())).toEqual(["one", "a", "b", "two", "c"]);
  });

  test("a page is added with the next number in its key, and taken away", () => {
    const more = addPage(blankDesign());
    expect(more.pages.map((page) => page.key)).toEqual(["page-1", "page-2"]);
    expect(removePage(more, 1).pages.map((page) => page.key)).toEqual(["page-1"]);
    expect(editPage(two(), 0, { title: "About you" }).pages[0].title).toBe("About you");
  });

  test("a question is added, replaced and removed on its page", () => {
    const added = addQuestion(two(), 1, question("d"));
    expect(added.pages[1].questions.map((item) => item.key)).toEqual(["c", "d"]);
    expect(replaceQuestion(added, 1, 1, question("e")).pages[1].questions[1].key).toBe("e");
    expect(removeQuestion(added, 0, 0).pages[0].questions.map((item) => item.key)).toEqual(["b"]);
  });

  test("a question moves up and down, and a move past an end changes nothing", () => {
    const down = moveQuestion(two(), 0, 0, 1);
    expect(down.pages[0].questions.map((item) => item.key)).toEqual(["b", "a"]);
    expect(moveQuestion(down, 0, 1, -1).pages[0].questions.map((item) => item.key)).toEqual(["a", "b"]);
    const same = two();
    expect(moveQuestion(same, 0, 0, -1)).toBe(same);
    expect(moveQuestion(same, 0, 1, 1)).toBe(same);
  });

  test("a question moves to the end of another page", () => {
    const moved = moveQuestionToPage(two(), 0, 0, 1);
    expect(moved.pages[0].questions.map((item) => item.key)).toEqual(["b"]);
    expect(moved.pages[1].questions.map((item) => item.key)).toEqual(["c", "a"]);
  });
});

describe("a question that can be saved", () => {
  const base = newQuestion("text", "Name", []);

  test("a title and the right choices and rows are enough", () => {
    expect(problemWith(base)).toBeNull();
    expect(problemWith(newQuestion("choices", "Pick", []))).toBeNull();
    expect(problemWith(newQuestion("matrix", "Grid", []))).toBeNull();
  });

  test("a question needs its title", () => {
    expect(problemWith({ ...base, label: "  " })).toBe("Give it a title.");
  });

  test("a list needs a choice, each with a name, none twice", () => {
    expect(problemWith({ ...newQuestion("choice", "Pick", []), choices: [] })).toBe("Add at least one choice.");
    expect(problemWith({ ...newQuestion("choice", "Pick", []), choices: [{ name: " ", colour: "blue" }] })).toBe("Every choice needs a name.");
    const twice = { ...newQuestion("choice", "Pick", []), choices: [{ name: "Yes", colour: "blue" }, { name: " yes ", colour: "blue" }] };
    expect(problemWith(twice)).toBe("Two choices have the same name.");
  });

  test("a grid needs a row, each with a name", () => {
    expect(problemWith({ ...newQuestion("matrix", "Grid", []), rows: [] })).toBe("Add at least one row.");
    expect(problemWith({ ...newQuestion("matrix", "Grid", []), rows: [{ label: "" }] })).toBe("Every row needs a name.");
  });
});
