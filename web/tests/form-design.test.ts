import { describe, expect, test } from "vitest";
import { blankDesign, keyOf, stateWords } from "@/lib/form-design";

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
