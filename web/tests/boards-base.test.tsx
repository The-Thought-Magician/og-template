import { describe, expect, test } from "vitest";
import type { Board, CardSummary } from "@/lib/api";
import { cardsOf, COLOURS, colourName, DUE_WORDS, dueState, moved, personName } from "@/lib/boards";

const card = (id: string, list_id: string, due_at: string | null = null, due_done = false): CardSummary => ({
  id,
  list_id,
  title: id,
  due_at,
  due_done,
  label_ids: [],
  people_ids: [],
  checklist: { done: 0, total: 0 },
  comment_count: 0,
  file_count: 0,
  has_description: false,
});

const lists = [
  { id: "l1", title: "To do" },
  { id: "l2", title: "Doing" },
  { id: "l3", title: "Done" },
];

const board = (cards: CardSummary[]): Board => ({
  id: "b1",
  title: "Plan",
  colour: "blue",
  archived: false,
  template: false,
  shared: false,
  team_id: "t1",
  role: "member",
  lists,
  labels: [],
  people: [],
  cards,
});

const ids = (value: Board) => value.cards.map((item) => item.id);

describe("cardsOf", () => {
  test("gives the cards of one list in their order", () => {
    const value = board([card("a", "l1"), card("b", "l2"), card("c", "l1")]);
    expect(cardsOf(value, "l1").map((item) => item.id)).toEqual(["a", "c"]);
    expect(cardsOf(value, "l3")).toEqual([]);
  });
});

describe("moved", () => {
  const start = () => board([card("a", "l1"), card("b", "l1"), card("c", "l2")]);

  test("puts the card at the end of another list", () => {
    const value = moved(start(), "a", "l2", null);
    expect(ids(value)).toEqual(["b", "c", "a"]);
    expect(value.cards[2].list_id).toBe("l2");
  });

  test("puts the card in front of another card of its list", () => {
    expect(ids(moved(start(), "c", "l1", "b"))).toEqual(["a", "c", "b"]);
  });

  test("puts the card at the end when the card in front is no longer in that list", () => {
    expect(ids(moved(start(), "a", "l2", "zz"))).toEqual(["b", "c", "a"]);
  });

  test("keeps the lists in order when the card goes to an empty list", () => {
    expect(ids(moved(start(), "a", "l3", null))).toEqual(["b", "c", "a"]);
    expect(moved(start(), "a", "l3", null).cards.map((item) => item.list_id)).toEqual(["l1", "l2", "l3"]);
  });

  test("drops the card when its list is not on this board", () => {
    expect(ids(moved(start(), "a", "elsewhere", null))).toEqual(["b", "c"]);
  });

  test("gives back the same board when the card is not on it", () => {
    const value = start();
    expect(moved(value, "zz", "l2", null)).toBe(value);
  });
});

describe("COLOURS", () => {
  test("has a readable chip for every colour, in light and dark", () => {
    expect(Object.keys(COLOURS).sort()).toEqual(["blue", "green", "grey", "orange", "pink", "purple", "red", "yellow"]);
    for (const classes of Object.values(COLOURS)) {
      expect(classes).toMatch(/\bbg-\S+/);
      expect(classes).toMatch(/\btext-\S+/);
      expect(classes).toMatch(/\bdark:bg-\S+/);
      expect(classes).toMatch(/\bdark:text-\S+/);
    }
    expect(COLOURS.grey).toContain("gray-");
  });
});

describe("personName", () => {
  const person = { user_id: "u1", name: null, email: "ada@example.com", role: "owner" as const };

  test("is the email while there is no name", () => {
    expect(personName(person)).toBe("ada@example.com");
  });

  test("is the name when there is one", () => {
    expect(personName({ ...person, name: "Ada" })).toBe("Ada");
  });
});

describe("dueState", () => {
  const now = new Date("2026-05-08T10:00:00Z");
  const due = (hours: number, done = false) => card("x", "l1", new Date(now.getTime() + hours * 3_600_000).toISOString(), done);

  test("says none without a date, and done once ticked, even when the date has passed", () => {
    expect(dueState(card("x", "l1"), now)).toBe("none");
    expect(dueState(due(-5, true), now)).toBe("done");
  });

  test("says late after the date, and soon within 24 hours of it", () => {
    expect(dueState(due(-1), now)).toBe("late");
    expect(dueState(due(2), now)).toBe("soon");
    expect(dueState(due(24), now)).toBe("soon");
    expect(dueState(due(25), now)).toBe("later");
  });
});

describe("DUE_WORDS", () => {
  test("says the due state in the same words everywhere", () => {
    expect(DUE_WORDS).toEqual({ none: "No date", done: "Done", late: "Late", soon: "Due soon", later: "Due" });
  });
});

describe("colourName", () => {
  test("says a colour with a capital letter", () => {
    expect(colourName("grey")).toBe("Grey");
    expect(colourName("blue")).toBe("Blue");
  });
});
