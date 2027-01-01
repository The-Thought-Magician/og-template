import { afterEach, describe, expect, test, vi } from "vitest";
import { answerColumns, answerWords, choiceNames, countedOnly, countedWords, downloadAnswers, groupWords, percentOf } from "@/lib/form-results";
import { blankDesign, newQuestion } from "@/lib/form-design";

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("the words of the results", () => {
  test("an empty cell is named, a choice by its name, and anything else as it is", () => {
    expect(groupWords(null, {})).toBe("Left empty");
    expect(groupWords(undefined, {})).toBe("Left empty");
    expect(groupWords("", {})).toBe("Left empty");
    expect(groupWords("c1", { c1: "Red" })).toBe("Red");
    expect(groupWords(7, {})).toBe("7");
    expect(groupWords("constructor", {})).toBe("constructor");
  });

  test("one cell of an answer is words: a name, a tick, a list, a file or nothing", () => {
    const names = { c1: "Red", c2: "Blue" };
    expect(answerWords(undefined, names)).toBe("");
    expect(answerWords("", names)).toBe("");
    expect(answerWords("c1", names)).toBe("Red");
    expect(answerWords("typed", names)).toBe("typed");
    expect(answerWords(3, names)).toBe("3");
    expect(answerWords(true, names)).toBe("Ticked");
    expect(answerWords(false, names)).toBe("Not ticked");
    expect(answerWords(["c2", "c1"], names)).toBe("Blue, Red");
    expect(answerWords({ id: "f1", secret: "s" }, names)).toBe("File");
  });

  test("a share is a whole percentage, and nothing answered is 0", () => {
    expect(percentOf(1, 3)).toBe(33);
    expect(percentOf(0, 0)).toBe(0);
  });
});

describe("the answers that are only counted", () => {
  test("the visitors' words and the files are counted, and the other kinds are charted", () => {
    for (const kind of ["text", "long_text", "url", "email", "phone", "file"] as const) expect(countedOnly(kind)).toBe(true);
    for (const kind of ["number", "checkbox", "date", "choice", "choices", "rating", "yes_no", "scale", "ranking", "matrix"] as const) expect(countedOnly(kind)).toBe(false);
  });

  test("the count says how many and where to read them, and nothing is said of none", () => {
    expect(countedWords(0)).toBe("No answers yet.");
    expect(countedWords(1)).toBe("1 answer. Read it under Single answers.");
    expect(countedWords(12)).toBe("12 answers. Read them under Single answers.");
  });
});

describe("the CSV of the answers", () => {
  test("the file is the table's title and answers, and the browser lets go of it", async () => {
    const calls: { route: string; body: unknown }[] = [];
    vi.stubGlobal("fetch", async (path: string, init: RequestInit) => {
      calls.push({ route: `${init.method} ${path}`, body: JSON.parse(init.body as string) });
      return new Response("a,b\n1,2", { headers: { "content-type": "text/csv" } });
    });
    const created = vi.fn(() => "blob:answers");
    const revoked = vi.fn();
    URL.createObjectURL = created;
    URL.revokeObjectURL = revoked;
    const clicks: HTMLAnchorElement[] = [];
    vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(function (this: HTMLAnchorElement) {
      clicks.push(this);
    });
    await downloadAnswers("k1", "Contact/us");
    expect(calls[0].route).toBe("POST /api/tables/k1/export");
    expect(calls[0].body).toMatchObject({ zone: expect.any(String) });
    expect(clicks[0].download).toBe("Contact_us answers.csv");
    expect(clicks[0].href).toBe("blob:answers");
    expect(revoked).toHaveBeenCalledWith("blob:answers");
  });
});

describe("the columns and the choice names of the answers", () => {
  test("each question with a column is one column, a grid has one for each row, and a section has none", () => {
    const design = blankDesign();
    const named = { ...newQuestion("text", "Name", []), column: "c-name" };
    const grid = { ...newQuestion("matrix", "Rate", []), column: null, rows: [{ label: "Food", column: "c-food" }, { label: "Rent" }] };
    design.pages = [{ key: "p", title: "", text: "", questions: [named, newQuestion("section", "About", []), grid] }];
    expect(answerColumns(design)).toEqual([
      { label: "Name", column: "c-name" },
      { label: "Rate: Food", column: "c-food" },
    ]);
  });

  test("a choice is named by its id, across the pages", () => {
    const design = blankDesign();
    const pick = { ...newQuestion("choice", "Pick", []), choices: [{ id: "c1", name: "Red", colour: "red" }, { name: "No id", colour: "blue" }] };
    design.pages = [{ key: "p", title: "", text: "", questions: [pick] }, { key: "r", title: "", text: "", questions: [] }];
    expect(choiceNames(design)).toEqual({ c1: "Red" });
  });
});
