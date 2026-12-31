import { describe, expect, test } from "vitest";
import type { Change } from "@/lib/live";
import { COLOURS } from "@/lib/boards";
import { boardWords, colourOf, editorOf, fresh, GONE_AFTER, gridWords, initials, type Present, received } from "@/lib/presence";

const ada: Present = { id: "u1", name: "Ada", box: "b1", row: "r1", column: "c1", card: "", editing: false, seen: 1000 };
const message = (over: Partial<Change> = {}): Change => ({ kind: "presence", id: "u2", name: "Bob", box: "b1", row: "r1", column: "c1", card: "", editing: "0", time: "t", ...over });

describe("colours and initials", () => {
  test("a person keeps one colour, taken from the board colours", () => {
    expect(colourOf("u1")).toBe(colourOf("u1"));
    expect(Object.values(COLOURS)).toContain(colourOf("u1"));
  });

  test("two letters at most, from the first two words", () => {
    expect(initials("Ada Lovelace")).toBe("AL");
    expect(initials("  ada   king  byron ")).toBe("AK");
    expect(initials("someone")).toBe("S");
  });
});

describe("received", () => {
  test("another person on this book joins the list, editing when they are", () => {
    const people = received([], message({ editing: "1" }), 5, "b1", "u1");
    expect(people).toEqual([{ id: "u2", name: "Bob", box: "b1", row: "r1", column: "c1", card: "", editing: true, seen: 5 }]);
  });

  test("the same person again replaces their earlier message", () => {
    const first = received([], message(), 5, "b1", "u1");
    const again = received(first, message({ row: "r2" }), 9, "b1", "u1");
    expect(again).toHaveLength(1);
    expect(again[0]).toMatchObject({ row: "r2", seen: 9, editing: false });
  });

  test("only presence of this book counts, from someone else", () => {
    const people = [ada];
    expect(received(people, message({ kind: "book" }), 5, "b1", "u1")).toBe(people);
    expect(received(people, message({ box: "b2" }), 5, "b1", "u1")).toBe(people);
    expect(received(people, message({ id: "u1" }), 5, "b1", "u1")).toBe(people);
  });
});

describe("fresh", () => {
  test("the same list comes back while everyone is recent", () => {
    const people = [ada];
    expect(fresh(people, 1000 + GONE_AFTER - 1)).toBe(people);
  });

  test("someone whose last message is 15 seconds old is gone", () => {
    expect(fresh([ada], 1000 + GONE_AFTER)).toEqual([]);
    expect(fresh([ada, { ...ada, id: "u2", seen: 20_000 }], 1000 + GONE_AFTER)).toEqual([{ ...ada, id: "u2", seen: 20_000 }]);
  });
});

describe("where people are", () => {
  test("the editor of a cell is found, and only while editing", () => {
    const editing = { ...ada, editing: true };
    expect(editorOf([editing], "r1", "c1")).toBe(editing);
    expect(editorOf([ada], "r1", "c1")).toBeUndefined();
    expect(editorOf([editing], "r2", "c1")).toBeUndefined();
  });

  test("a grid place is in words, by row number and column title", () => {
    const titles = { c1: "Name" };
    expect(gridWords({ ...ada, row: "", column: "" }, ["r1"], titles)).toBe("on this book");
    expect(gridWords({ ...ada, column: "" }, ["r0", "r1"], titles)).toBe("on row 2");
    expect(gridWords(ada, ["r0", "r1"], titles)).toBe("on row 2, Name");
    expect(gridWords({ ...ada, editing: true }, ["r0", "r1"], titles)).toBe("editing row 2, Name");
    expect(gridWords(ada, ["r0"], titles)).toBe("on a row not shown here, Name");
    expect(gridWords(ada, ["r1"], {})).toBe("on row 1, a column not shown here");
  });

  test("a board place is in words, by card title", () => {
    const titles = { a: "Write" };
    expect(boardWords({ ...ada, card: "" }, titles)).toBe("on this board");
    expect(boardWords({ ...ada, card: "a" }, titles)).toBe('on the card "Write"');
    expect(boardWords({ ...ada, card: "z" }, titles)).toBe("on a card not on this board");
  });
});
