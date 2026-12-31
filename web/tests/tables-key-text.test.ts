import { describe, expect, test } from "vitest";
import type { Book, BookTable, TableColumn } from "@/lib/api";
import { contextOf, dayText, keyText } from "@/lib/tables";

const book: Book = {
  id: "b1",
  title: "Plan",
  colour: "blue",
  archived: false,
  team_id: "t",
  role: "member",
  people: [{ user_id: "u1", name: "Ada", email: "ada@example.com", role: "owner" }],
  tables: [] as BookTable[],
};
const ctx = contextOf(book, "UTC");
const col = (kind: TableColumn["kind"], options: Record<string, unknown> = {}): TableColumn => ({ id: "c", title: "C", kind, options });
const choices = { choices: [{ id: "x1", name: "Doing", colour: "blue" }] };

describe("the heading of a group", () => {
  test("an empty key reads as Empty", () => {
    expect(keyText(col("text"), null, ctx)).toBe("Empty");
  });

  test("a linked row reads as its name", () => {
    expect(keyText(col("link"), { id: "r1", name: "Launch" }, ctx)).toBe("Launch");
  });

  test("a checkbox reads as yes or no", () => {
    expect(keyText(col("checkbox"), true, ctx)).toBe("Yes");
    expect(keyText(col("checkbox"), false, ctx)).toBe("No");
  });

  test("a choice reads as its name, and a removed one as removed", () => {
    expect(keyText(col("choice", choices), "x1", ctx)).toBe("Doing");
    expect(keyText(col("choice", choices), "x9", ctx)).toBe("Removed choice");
    expect(keyText(col("choices", choices), "x1", ctx)).toBe("Doing");
  });

  test("a person reads as the name of the member, or as a former member", () => {
    expect(keyText(col("person"), "u1", ctx)).toBe("Ada");
    expect(keyText(col("created_by"), "u9", ctx)).toBe("Former member");
  });

  test("a day reads as its date, and a number or a text as it is", () => {
    expect(keyText(col("date"), "2026-12-31", ctx)).toBe(dayText("2026-12-31"));
    expect(keyText(col("number", { decimals: 0 }), "12.5", ctx)).toBe("12.5");
    expect(keyText(col("text"), "Plain", ctx)).toBe("Plain");
  });
});
