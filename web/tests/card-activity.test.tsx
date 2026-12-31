import { render, screen, within } from "@testing-library/react";
import type { ComponentProps } from "react";
import { expect, test, vi } from "vitest";
import { sentence } from "@/components/boards/card-activity";
import { CardDialog } from "@/components/boards/card-dialog";
import { SessionProvider } from "@/components/session";
import type { Board, CardEvent } from "@/lib/api";
import { config, json, serve, user } from "./server";

const people = [
  { user_id: "u1", name: "Ada", email: "ada@example.com", role: "owner" as const },
  { user_id: "u2", name: null, email: "bo@example.com", role: "member" as const },
];
const plan: Board = {
  id: "b1",
  title: "Plan",
  colour: "blue",
  archived: false,
  template: false,
  shared: false,
  team_id: "t1",
  role: "member",
  lists: [{ id: "l1", title: "To do" }],
  labels: [],
  people,
  cards: [],
};

const event = (over: Partial<CardEvent>): CardEvent => ({
  id: 1,
  kind: "comment_added",
  user_id: "u1",
  by: "Ada",
  person_id: null,
  person: null,
  name: null,
  created_at: "2026-05-01T10:00:00Z",
  ...over,
});

/** One line for every kind the API can record, with the sentence it must give. */
const cases: [CardEvent["kind"], Partial<CardEvent>, string][] = [
  ["card_created", { name: "Write the plan" }, "Ada created the card."],
  ["card_moved", { name: "Doing" }, "Ada moved this to Doing."],
  ["card_renamed", {}, "Ada renamed the card."],
  ["description_changed", {}, "Ada changed the description."],
  ["due_changed", {}, "Ada changed the due date."],
  ["due_done", {}, "Ada marked the due date done."],
  ["due_not_done", {}, "Ada marked the due date not done."],
  ["card_archived", {}, "Ada archived the card."],
  ["card_restored", {}, "Ada brought the card back."],
  ["label_added", { name: "Urgent" }, "Ada added the label Urgent."],
  ["label_removed", { name: "Urgent" }, "Ada removed the label Urgent."],
  ["person_added", { person_id: "u2", person: "Cy" }, "Ada added Cy to the card."],
  ["person_removed", { person_id: "u2", person: "Cy" }, "Ada took Cy off the card."],
  ["checklist_added", { name: "Packing" }, "Ada added the checklist Packing."],
  ["comment_added", {}, "Ada commented."],
  ["file_added", { name: "notes.txt" }, "Ada attached the file notes.txt."],
  ["file_removed", { name: "notes.txt" }, "Ada removed the file notes.txt from the card."],
  ["rule", { name: "tick" }, "A rule ticked all its items."],
  ["rule", { name: "assign", person_id: "u2", person: "Cy" }, "A rule added Cy to the card."],
];

test.each(cases)("%s says its own plain sentence", (kind, extra, words) => {
  expect(sentence(event({ kind, ...extra }), plan)).toBe(words);
});

test("every kind the API can record has a sentence of its own", () => {
  const sentences = cases.map(([kind, extra]) => sentence(event({ kind, ...extra }), plan));
  expect(new Set(sentences).size).toBe(19);
  expect(cases.map(([kind]) => kind).sort()).toEqual(
    [
      "card_archived",
      "card_created",
      "card_moved",
      "card_renamed",
      "card_restored",
      "checklist_added",
      "comment_added",
      "description_changed",
      "due_changed",
      "due_done",
      "due_not_done",
      "file_added",
      "file_removed",
      "label_added",
      "label_removed",
      "person_added",
      "person_removed",
      "rule",
      "rule",
    ].sort(),
  );
  for (const words of sentences) expect(words).toMatch(/\.$/);
});

test("a member without a name is shown by their email, from the team's people", () => {
  expect(sentence(event({ kind: "comment_added", user_id: "u2", by: null }), plan)).toBe("bo@example.com commented.");
});

test("a person without a name who is no longer in the team is a former member", () => {
  expect(sentence(event({ kind: "comment_added", user_id: "u9", by: null }), plan)).toBe("Former member commented.");
});

test("a person who was taken off the card is named by their email when they have no name", () => {
  expect(sentence(event({ kind: "person_removed", person_id: "u2", person: null }), plan)).toBe(
    "Ada took bo@example.com off the card.",
  );
});

test("shows the card's activity, newest first, each with its time", async () => {
  serve({
    "GET /api/config": () => json(config),
    "GET /api/auth/me": () => json(user),
    "GET /api/teams/t1/boards": () => json([]),
    "GET /api/cards/c1": () =>
      json({
        id: "c1",
        list_id: "l1",
        title: "Write the plan",
        due_at: null,
        due_done: false,
        label_ids: [],
        people_ids: [],
        checklist: { done: 0, total: 0 },
        comment_count: 0,
        file_count: 0,
        has_description: false,
        board_id: "b1",
        description: "",
        archived: false,
        checklists: [],
        links: [],
        comments: [],
        files: [],
        activity: [event({ id: 2, kind: "card_moved", name: "Doing" }), event({ id: 1, kind: "card_created", name: "Write the plan" })],
      }),
  });
  const props: ComponentProps<typeof CardDialog> = { board: plan, cardId: "c1", version: 1, act: async () => true, move: vi.fn(), onClose: vi.fn() };
  render(
    <SessionProvider>
      <CardDialog {...props} />
    </SessionProvider>,
  );
  const items = await within(await screen.findByRole("region", { name: "Activity" })).findAllByRole("listitem");
  expect(items).toHaveLength(2);
  expect(items[0]).toHaveTextContent("Ada moved this to Doing.");
  expect(items[1]).toHaveTextContent("Ada created the card.");
  expect(items[0].querySelector("time")).toHaveAttribute("datetime", "2026-05-01T10:00:00Z");
});

test("says when a card has no activity yet", async () => {
  serve({
    "GET /api/config": () => json(config),
    "GET /api/auth/me": () => json(user),
    "GET /api/teams/t1/boards": () => json([]),
    "GET /api/cards/c1": () =>
      json({
        id: "c1",
        list_id: "l1",
        title: "Write the plan",
        due_at: null,
        due_done: false,
        label_ids: [],
        people_ids: [],
        checklist: { done: 0, total: 0 },
        comment_count: 0,
        file_count: 0,
        has_description: false,
        board_id: "b1",
        description: "",
        archived: false,
        checklists: [],
        links: [],
        comments: [],
        files: [],
        activity: [],
      }),
  });
  const props: ComponentProps<typeof CardDialog> = { board: plan, cardId: "c1", version: 1, act: async () => true, move: vi.fn(), onClose: vi.fn() };
  render(
    <SessionProvider>
      <CardDialog {...props} />
    </SessionProvider>,
  );
  expect(await screen.findByText("No activity yet.")).toBeInTheDocument();
});
