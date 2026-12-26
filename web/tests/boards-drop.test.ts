import { expect, test } from "vitest";
import { dropAt, stays, type Area, type Rect } from "@/components/boards/drop";
import type { Board, CardSummary } from "@/lib/api";

const box = (left: number, top: number, right: number, bottom: number): Rect => ({ left, top, right, bottom });

// Three lists side by side. The first has two cards, one above the other.
const lists: Area[] = [
  {
    id: "l1",
    box: box(0, 0, 100, 300),
    cards: [
      { id: "a", box: box(0, 0, 100, 50) },
      { id: "b", box: box(0, 60, 100, 110) },
    ],
  },
  { id: "l2", box: box(120, 0, 220, 300), cards: [{ id: "c", box: box(120, 0, 220, 50) }] },
  { id: "l3", box: box(240, 0, 340, 300), cards: [] },
];

test("lands in front of the first card whose middle is below the pointer", () => {
  expect(dropAt(lists, 50, 10, "z")).toEqual({ listId: "l1", before: "a" });
  expect(dropAt(lists, 50, 30, "z")).toEqual({ listId: "l1", before: "b" });
  expect(dropAt(lists, 50, 200, "z")).toEqual({ listId: "l1", before: null });
});

test("lands at the end of an empty list", () => {
  expect(dropAt(lists, 290, 100, "z")).toEqual({ listId: "l3", before: null });
});

test("is nowhere outside the lists, and the right and bottom edges are outside", () => {
  expect(dropAt(lists, 110, 10, "z")).toBeNull();
  expect(dropAt(lists, 100, 10, "z")).toBeNull();
  expect(dropAt(lists, 50, 300, "z")).toBeNull();
  expect(dropAt(lists, -1, 10, "z")).toBeNull();
});

test("never places a card in front of itself", () => {
  expect(dropAt(lists, 50, 10, "a")).toEqual({ listId: "l1", before: "b" });
});

test("a card dragged out of a list that has no other card lands at the end of it", () => {
  expect(dropAt(lists, 150, 10, "c")).toEqual({ listId: "l2", before: null });
});

const card = (id: string, list_id: string): CardSummary => ({
  id,
  list_id,
  title: id,
  due_at: null,
  due_done: false,
  label_ids: [],
  people_ids: [],
  checklist: { done: 0, total: 0 },
  comment_count: 0,
  file_count: 0,
  has_description: false,
});

const plan: Board = {
  id: "b1",
  title: "Plan",
  colour: "blue",
  archived: false,
  template: false,
  shared: false,
  team_id: "t1",
  role: "member",
  lists: [
    { id: "l1", title: "To do" },
    { id: "l2", title: "Doing" },
  ],
  labels: [],
  people: [],
  cards: [card("a", "l1"), card("b", "l1"), card("c", "l2")],
};

test("a drop where the card already is stays put, and any other place does not", () => {
  expect(stays(plan, plan.cards[0], { listId: "l1", before: "b" })).toBe(true);
  expect(stays(plan, plan.cards[0], { listId: "l1", before: null })).toBe(false);
  expect(stays(plan, plan.cards[0], { listId: "l2", before: "c" })).toBe(false);
});

test("the last card of a list stays put when it is dropped at the end", () => {
  expect(stays(plan, plan.cards[1], { listId: "l1", before: null })).toBe(true);
  expect(stays(plan, plan.cards[2], { listId: "l2", before: null })).toBe(true);
});
