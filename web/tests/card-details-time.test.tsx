import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, expect, test, vi } from "vitest";
import { CardDialog } from "@/components/boards/card-dialog";
import { isoOf, localInput } from "@/components/boards/card-details";
import { SessionProvider } from "@/components/session";
import type { Board, Card } from "@/lib/api";
import { config, json, serve, user } from "./server";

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
  people: [{ user_id: "u1", name: "Ada", email: "ada@example.com", role: "owner" as const }],
  cards: [],
};
const sheet = (over: Partial<Card> = {}): Card => ({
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
  ...over,
});

afterEach(() => {
  vi.unstubAllEnvs();
});

function mount(card: Card) {
  serve({
    "GET /api/config": () => json(config),
    "GET /api/auth/me": () => json(user),
    "GET /api/teams/t1/boards": () => json([]),
    "GET /api/cards/c1": () => json(card),
  });
  render(
    <SessionProvider>
      <CardDialog board={plan} cardId="c1" version={1} act={async () => true} move={async () => ""} onClose={vi.fn()} />
    </SessionProvider>,
  );
}

test("reads and writes local times across a daylight saving change", async () => {
  vi.stubEnv("TZ", "America/New_York");
  // The clocks change at 07:00 UTC on 8 March 2026 (from 02:00 to 03:00 local).
  expect(localInput("2026-03-08T06:30:00Z")).toBe("2026-03-08T01:30");
  expect(localInput("2026-03-08T07:30:00Z")).toBe("2026-03-08T03:30");
  expect(isoOf("2026-03-08T01:30")).toBe("2026-03-08T06:30:00.000Z");
  expect(isoOf("2026-03-08T03:30")).toBe("2026-03-08T07:30:00.000Z");
  // In November the clocks change back, so 07:00 local is 12:00 UTC.
  expect(localInput("2026-11-01T12:00:00Z")).toBe("2026-11-01T07:00");
  expect(isoOf("2026-11-01T07:00")).toBe("2026-11-01T12:00:00.000Z");
});

test("the due date input shows and sends the same instant as the card", async () => {
  vi.stubEnv("TZ", "Asia/Kolkata");
  const due = "2026-05-08T04:30:00.000Z";
  mount(sheet({ due_at: due }));
  await userEvent.click(await screen.findByRole("button", { name: "Edit the due date" }));
  expect(screen.getByLabelText("Due date and time")).toHaveValue("2026-05-08T10:00");
  expect(isoOf(localInput(due))).toBe(due);
});
