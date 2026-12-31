import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { expect, test, vi } from "vitest";
import { CardDialog } from "@/components/boards/card-dialog";
import { SessionProvider } from "@/components/session";
import type { Board, Card, CardLink } from "@/lib/api";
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
  people: [],
  cards: [],
};

const sheet = (links: CardLink[]): Card => ({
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
  links,
  comments: [],
  files: [],
  activity: [],
});

const docs: CardLink = { id: "k1", name: "Design notes", url: "https://docs.example.test/design" };
const bare: CardLink = { id: "k2", name: "https://example.test/bare", url: "https://example.test/bare" };
const odd: CardLink = { id: "k3", name: "Odd link", url: "javascript:alert(1)" };
const broken: CardLink = { id: "k4", name: "Broken link", url: "not an address" };

// The board's own act, which answers false when a change fails instead of throwing.
const attempt = async (change: () => Promise<unknown>) => {
  try {
    await change();
    return true;
  } catch {
    return false;
  }
};

function mount(role: Board["role"], links: CardLink[], routes: Parameters<typeof serve>[0] = {}) {
  const calls = serve({
    "GET /api/config": () => json(config),
    "GET /api/auth/me": () => json(user),
    "GET /api/cards/c1": () => json(sheet(links)),
    "GET /api/teams/t1/boards": () => json([]),
    ...routes,
  });
  render(
    <SessionProvider>
      <CardDialog board={{ ...plan, role }} cardId="c1" version={1} act={attempt} move={vi.fn()} onClose={vi.fn()} />
    </SessionProvider>,
  );
  return calls;
}

test("a card without links has no Links part", async () => {
  mount("member", []);
  expect(await screen.findByRole("heading", { name: "Write the plan" })).toBeInTheDocument();
  expect(screen.queryByRole("region", { name: "Links" })).toBeNull();
});

test("a link opens in a new tab without a referrer and shows its address under a different name", async () => {
  mount("member", [docs, bare]);
  const link = await screen.findByRole("link", { name: "Design notes" });
  expect(link).toHaveAttribute("href", "https://docs.example.test/design");
  expect(link).toHaveAttribute("target", "_blank");
  expect(link).toHaveAttribute("rel", "noopener noreferrer");
  expect(screen.getByText("https://docs.example.test/design")).toBeInTheDocument();
  expect(screen.getByRole("link", { name: "https://example.test/bare" })).toBeInTheDocument();
  expect(screen.getAllByText("https://example.test/bare")).toHaveLength(1);
});

test("an address that is not http or https is shown as text, never as a link", async () => {
  mount("member", [odd, broken]);
  expect(await screen.findByText("Odd link")).toBeInTheDocument();
  expect(screen.queryByRole("link", { name: "Odd link" })).toBeNull();
  expect(screen.getByText("javascript:alert(1)")).toBeInTheDocument();
  expect(screen.getByText("Broken link")).toBeInTheDocument();
  expect(screen.queryByRole("link", { name: "Broken link" })).toBeNull();
});

test("a viewer sees the links and no Delete", async () => {
  mount("viewer", [docs]);
  expect(await screen.findByRole("link", { name: "Design notes" })).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Delete the link Design notes" })).toBeNull();
});

test("a member deletes a link after asking, and is told it is done", async () => {
  const calls = mount("member", [docs], {
    "DELETE /api/links/k1": () => new Response(null, { status: 204 }),
  });
  await userEvent.click(await screen.findByRole("button", { name: "Delete the link Design notes" }));
  expect(screen.getByText("Delete the link Design notes? This cannot be undone.")).toBeInTheDocument();
  expect(calls.map((call) => call.route)).not.toContain("DELETE /api/links/k1");
  await userEvent.click(screen.getByRole("button", { name: "Yes, delete" }));
  expect(await screen.findByText("Deleted the link.")).toBeInTheDocument();
  expect(calls.map((call) => call.route)).toContain("DELETE /api/links/k1");
});

test("a failed delete says why", async () => {
  mount("member", [docs], { "DELETE /api/links/k1": () => json({ detail: "This link is gone." }, 404) });
  await userEvent.click(await screen.findByRole("button", { name: "Delete the link Design notes" }));
  await userEvent.click(screen.getByRole("button", { name: "Yes, delete" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("This link is gone.");
});
