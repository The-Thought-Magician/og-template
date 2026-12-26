import { act, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { expect, test, vi } from "vitest";
import BoardPage from "@/app/boards/[id]/page";
import type { Board, CardSummary } from "@/lib/api";
import { router, url } from "./navigation";
import { Boundary, config, json, notFoundDigest, open, signedOut } from "./server";

// The card dialog is built elsewhere; the page only needs to open it and close it.
vi.mock("@/components/boards/card-dialog", async () => {
  const { createElement } = await import("react");
  return {
    CardDialog: ({ cardId, onClose }: { cardId: string; onClose: () => void }) =>
      createElement("section", { "aria-label": "Card stand-in" }, createElement("p", null, `Open card ${cardId}`), createElement("button", { onClick: onClose }, "Close the stand-in")),
  };
});

const on = () => json({ ...config, boards: true });
const empty = () => new Response(null, { status: 204 });
const refused = (status: number, detail: string) => () => json({ detail }, status);

const card = (id: string, list_id: string, title: string): CardSummary => ({
  id,
  list_id,
  title,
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
  id: "i1",
  title: "Plan",
  colour: "blue",
  archived: false,
  team_id: "t1",
  role: "member",
  lists: [
    { id: "l1", title: "To do" },
    { id: "l2", title: "Doing" },
  ],
  labels: [],
  people: [],
  cards: [card("a", "l1", "Write"), card("c", "l2", "Ship")],
};

const teamBoards = () => json([{ id: "i1", title: "Plan", colour: "blue", archived: false }]);

/** An answer the test sends by hand, when it chooses. */
function held() {
  let send!: (response: Response) => void;
  const pending = new Promise<Response>((resolve) => {
    send = resolve;
  });
  return { answer: () => pending, send };
}

type Routes = Parameters<typeof open>[1];
const page = (routes: Routes = {}) => open(<BoardPage />, { "GET /api/config": on, "GET /api/boards/i1": () => json(plan), "GET /api/teams/t1/boards": teamBoards, ...routes });

test("is not there while boards are off", async () => {
  open(
    <Boundary>
      <BoardPage />
    </Boundary>,
    { "GET /api/boards/i1": () => json(plan) },
  );
  expect(await screen.findByText(notFoundDigest)).toBeInTheDocument();
});

test("sends a signed out visitor to log in", async () => {
  open(<BoardPage />, { "GET /api/config": on, "GET /api/auth/me": signedOut });
  await waitFor(() => expect(router.replace).toHaveBeenCalledWith("/login"));
});

test("is not there when the board cannot be found", async () => {
  open(
    <Boundary>
      <BoardPage />
    </Boundary>,
    { "GET /api/config": on, "GET /api/boards/i1": () => json({ detail: "Not found." }, 404) },
  );
  expect(await screen.findByText(notFoundDigest)).toBeInTheDocument();
});

test("shows the board's title, its lists and cards, and says it is loading until then", async () => {
  page();
  expect(screen.getByText("Loading")).toBeInTheDocument();
  expect(await screen.findByRole("heading", { level: 1, name: "Plan" })).toBeInTheDocument();
  expect(screen.queryByText("Loading")).toBeNull();
  expect(screen.getByRole("region", { name: "To do" })).toHaveTextContent("Write");
  expect(screen.getByRole("region", { name: "Doing" })).toHaveTextContent("Ship");
  expect(document.title).toBe("Plan · Acme");
});

test("says when the board cannot be read", async () => {
  page({ "GET /api/boards/i1": refused(500, "Try again later.") });
  expect(await screen.findByRole("alert")).toHaveTextContent("Try again later.");
  expect(screen.queryByText("Loading")).toBeNull();
});

test("opening a card puts it in the address, so Back closes it", async () => {
  page();
  await userEvent.click(await screen.findByRole("button", { name: "Write" }));
  expect(router.push).toHaveBeenCalledWith("/boards/i1?card=a");
});

test("opening a card keeps the other parts of the address", async () => {
  Object.assign(url, { search: "view=table" });
  page();
  await userEvent.click(await screen.findByRole("button", { name: "Write" }));
  expect(router.push).toHaveBeenCalledWith("/boards/i1?view=table&card=a");
});

test("a card in the address opens over the board, and closing it takes the card out of the address", async () => {
  Object.assign(url, { search: "card=a" });
  page();
  expect(await screen.findByText("Open card a")).toBeInTheDocument();
  await userEvent.click(screen.getByRole("button", { name: "Close the stand-in" }));
  expect(router.replace).toHaveBeenCalledWith("/boards/i1");
});

test("closing a card keeps the other parts of the address", async () => {
  Object.assign(url, { search: "card=a&view=table" });
  page();
  await userEvent.click(await screen.findByRole("button", { name: "Close the stand-in" }));
  expect(router.replace).toHaveBeenCalledWith("/boards/i1?view=table");
});

test("a card in the address waits for the board before it opens", async () => {
  Object.assign(url, { search: "card=a" });
  const waiting = held();
  page({ "GET /api/boards/i1": waiting.answer });
  await act(async () => {});
  expect(screen.queryByText("Open card a")).toBeNull();
  await act(async () => waiting.send(json(plan)));
  expect(await screen.findByText("Open card a")).toBeInTheDocument();
});

test("a move says it was made, and a move that fails says why", async () => {
  const calls = page({ "POST /api/cards/a/move": empty });
  await userEvent.click(await screen.findByRole("button", { name: "Move Write" }));
  await userEvent.selectOptions(screen.getByRole("combobox", { name: "List" }), "l2");
  await userEvent.click(screen.getByRole("button", { name: "Move" }));
  expect(await screen.findByRole("status")).toHaveTextContent("Moved the card.");
  expect(calls.filter((call) => call.route === "POST /api/cards/a/move")).toHaveLength(1);
});

test("a move that fails on the page says why", async () => {
  page({ "POST /api/cards/a/move": refused(409, "The board is full.") });
  await userEvent.click(await screen.findByRole("button", { name: "Move Write" }));
  await userEvent.click(screen.getByRole("button", { name: "Move" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("The board is full.");
});
