import { act, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { expect, test, vi } from "vitest";
import { MoveCard } from "@/components/boards/move-card";
import { SessionProvider } from "@/components/session";
import type { Board, CardSummary } from "@/lib/api";
import { config, json, open, serve, user } from "./server";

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

const summary = (id: string, title: string, archived = false) => ({ id, title, colour: "blue", archived });
const teamBoards = () => json([summary("b1", "Plan"), summary("b2", "Old", true), summary("b3", "Launch"), summary("b4", "Ideas")]);
const launch: Board = { ...plan, id: "b3", title: "Launch", lists: [{ id: "l9", title: "Backlog" }], cards: [] };
const ideas: Board = { ...plan, id: "b4", title: "Ideas", lists: [{ id: "l7", title: "Later" }], cards: [] };

/** An answer that is sent by hand, when the test chooses. */
function held() {
  let send!: (response: Response) => void;
  const pending = new Promise<Response>((resolve) => {
    send = resolve;
  });
  return { answer: () => pending, send };
}

type Routes = Parameters<typeof open>[1];

/** The form on the first card. `update` shows the same form again with the board changed, as a live reading does. */
function form(routes: Routes = {}, onMove = vi.fn(), current: CardSummary = plan.cards[0]) {
  const calls = serve({
    "GET /api/config": () => json(config),
    "GET /api/auth/me": () => json(user),
    "GET /api/teams/t1/boards": teamBoards,
    ...routes,
  });
  const view = render(
    <SessionProvider>
      <MoveCard board={plan} card={current} onMove={onMove} />
    </SessionProvider>,
  );
  const update = (next: Board) =>
    view.rerender(
      <SessionProvider>
        <MoveCard board={next} card={current} onMove={onMove} />
      </SessionProvider>,
    );
  return { calls, onMove, update };
}

const choose = (label: string, value: string) => userEvent.selectOptions(screen.getByRole("combobox", { name: label }), value);
const move = () => screen.getByRole("button", { name: "Move" });
const loaded = () => screen.findByRole("option", { name: "Launch" });
const values = (label: string) => [...screen.getByRole("combobox", { name: label }).querySelectorAll("option")].map((option) => option.value);
const settle = () =>
  act(
    () =>
      new Promise<void>((resolve) => {
        setTimeout(resolve, 10);
      }),
  );

test("reads the team's boards when it opens, and offers the ones not archived", async () => {
  const { calls } = form();
  await loaded();
  expect([...screen.getByRole("combobox", { name: "Board" }).querySelectorAll("option")].map((option) => option.textContent)).toEqual([
    "Plan",
    "Launch",
    "Ideas",
  ]);
  expect(calls.map((call) => call.route)).toContain("GET /api/teams/t1/boards");
});

test("moves the card in front of the card that was after it by default", async () => {
  const { onMove } = form();
  await loaded();
  await userEvent.click(move());
  expect(onMove).toHaveBeenCalledWith("l1", "b");
});

test("moves the card to the end of another list when the list is changed", async () => {
  const { onMove } = form();
  await loaded();
  await choose("List", "l2");
  expect(screen.getByRole("combobox", { name: "Position" })).toHaveValue("2");
  await userEvent.click(move());
  expect(onMove).toHaveBeenCalledWith("l2", null);
});

test("puts the card in front of the card at the chosen position", async () => {
  const { onMove } = form();
  await loaded();
  await choose("List", "l2");
  await choose("Position", "1");
  await userEvent.click(move());
  expect(onMove).toHaveBeenCalledWith("l2", "c");
});

test("offers every place in the list, and never the card itself", async () => {
  form();
  await loaded();
  expect(values("Position")).toEqual(["1", "2"]);
  await choose("List", "l2");
  expect(values("Position")).toEqual(["1", "2"]);
});

test("moves the card to a list of another board of the team", async () => {
  const { calls, onMove } = form({ "GET /api/boards/b3": () => json(launch) });
  await loaded();
  await choose("Board", "b3");
  expect(await screen.findByRole("option", { name: "Backlog" })).toBeInTheDocument();
  expect(calls.map((call) => call.route)).toContain("GET /api/boards/b3");
  await userEvent.click(move());
  expect(onMove).toHaveBeenCalledWith("l9", null);
});

test("cannot move while another board is still loading", async () => {
  const waiting = held();
  form({ "GET /api/boards/b3": waiting.answer });
  await loaded();
  await choose("Board", "b3");
  expect(move()).toBeDisabled();
  await act(async () => waiting.send(json(launch)));
  await waitFor(() => expect(move()).toBeEnabled());
});

test("cannot move to a board with no lists", async () => {
  form({ "GET /api/boards/b3": () => json({ ...launch, lists: [] }) });
  await loaded();
  await choose("Board", "b3");
  await waitFor(() => expect(values("List")).toEqual([]));
  expect(move()).toBeDisabled();
});

test("goes back to this board's own first list when this board is picked again", async () => {
  const { onMove } = form({ "GET /api/boards/b3": () => json(launch) });
  await loaded();
  await choose("Board", "b3");
  await screen.findByRole("option", { name: "Backlog" });
  await choose("Board", "b1");
  expect(screen.getByRole("combobox", { name: "List" })).toHaveValue("l1");
  await userEvent.click(move());
  expect(onMove).toHaveBeenCalledWith("l1", null);
});

test("ignores a board chosen earlier whose answer comes late", async () => {
  const waiting = held();
  const { onMove } = form({ "GET /api/boards/b3": waiting.answer, "GET /api/boards/b4": () => json(ideas) });
  await loaded();
  await choose("Board", "b3");
  await choose("Board", "b4");
  expect(await screen.findByRole("option", { name: "Later" })).toBeInTheDocument();
  await act(async () => waiting.send(json(launch)));
  await settle();
  expect(screen.queryByRole("option", { name: "Backlog" })).toBeNull();
  await userEvent.click(move());
  expect(onMove).toHaveBeenCalledWith("l7", null);
});

test("says when the boards cannot be read", async () => {
  form({ "GET /api/teams/t1/boards": () => json({ detail: "Try again later." }, 500) });
  expect(await screen.findByRole("alert")).toHaveTextContent("Try again later.");
});

test("says when the chosen board cannot be read, and ignores a late failure for a board no longer chosen", async () => {
  const waiting = held();
  form({ "GET /api/boards/b3": () => json({ detail: "Gone for now." }, 500), "GET /api/boards/b4": waiting.answer });
  await loaded();
  await choose("Board", "b4");
  await choose("Board", "b3");
  expect(await screen.findByRole("alert")).toHaveTextContent("Gone for now.");
  await act(async () => waiting.send(json({ detail: "Late failure." }, 500)));
  await settle();
  expect(screen.getByRole("alert")).toHaveTextContent("Gone for now.");
});

test("a card that is last in its list moves to the end by default", async () => {
  const onMove = vi.fn();
  open(<MoveCard board={plan} card={plan.cards[1]} onMove={onMove} />, { "GET /api/teams/t1/boards": teamBoards });
  await loaded();
  expect(values("Position")).toEqual(["1", "2"]);
  expect(screen.getByRole("combobox", { name: "Position" })).toHaveValue("2");
  await userEvent.click(move());
  expect(onMove).toHaveBeenCalledWith("l1", null);
});

test("moves the card to the end of the list when the last place is picked", async () => {
  const { onMove } = form();
  await loaded();
  await choose("List", "l2");
  await choose("Position", "1");
  await choose("Position", "2");
  await userEvent.click(move());
  expect(onMove).toHaveBeenCalledWith("l2", null);
});

test("when the list chosen is gone from the board, shows and sends the card's own list", async () => {
  const { onMove, update } = form();
  await loaded();
  await choose("List", "l2");
  update({ ...plan, lists: [{ id: "l1", title: "To do" }], cards: [card("a", "l1"), card("b", "l1")] });
  expect(screen.getByRole("combobox", { name: "List" })).toHaveValue("l1");
  expect(screen.getByRole("combobox", { name: "Position" })).toHaveValue("2");
  await userEvent.click(move());
  expect(onMove).toHaveBeenCalledWith("l1", null);
});

test("when the place chosen is gone from the board, shows and sends the end of the list", async () => {
  const { onMove, update } = form();
  await loaded();
  await choose("List", "l2");
  await choose("Position", "1");
  update({ ...plan, cards: [card("a", "l1"), card("b", "l1")] });
  expect(screen.getByRole("combobox", { name: "Position" })).toHaveValue("1");
  expect(values("Position")).toEqual(["1"]);
  await userEvent.click(move());
  expect(onMove).toHaveBeenCalledWith("l2", null);
});

test("drops a board's read error when another board is picked", async () => {
  const waiting = held();
  form({ "GET /api/boards/b3": () => json({ detail: "Gone for now." }, 500), "GET /api/boards/b4": waiting.answer });
  await loaded();
  await choose("Board", "b3");
  expect(await screen.findByRole("alert")).toHaveTextContent("Gone for now.");
  await choose("Board", "b4");
  expect(screen.queryByRole("alert")).toBeNull();
});

test("says the card loses its labels when another board is picked and the card has labels", async () => {
  form({ "GET /api/boards/b3": () => json(launch) }, vi.fn(), { ...plan.cards[0], label_ids: ["x"] });
  await loaded();
  expect(screen.queryByText("The card loses its labels on another board.")).toBeNull();
  await choose("Board", "b3");
  expect(await screen.findByText("The card loses its labels on another board.")).toBeInTheDocument();
});

test("says nothing about labels while the card's own board is picked", async () => {
  form({ "GET /api/boards/b3": () => json(launch) }, vi.fn(), { ...plan.cards[0], label_ids: ["x"] });
  await loaded();
  await choose("Board", "b3");
  await choose("Board", "b1");
  expect(screen.queryByText("The card loses its labels on another board.")).toBeNull();
});

test("says nothing about labels when the card has none", async () => {
  form({ "GET /api/boards/b3": () => json(launch) });
  await loaded();
  await choose("Board", "b3");
  expect(screen.queryByText("The card loses its labels on another board.")).toBeNull();
});
