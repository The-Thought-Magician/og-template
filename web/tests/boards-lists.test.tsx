import { act, cleanup, fireEvent, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { Lists } from "@/components/boards/lists";
import { useBoard } from "@/components/boards/use-board";
import type { Board, CardSummary } from "@/lib/api";
import { json, open } from "./server";

// A harness reads the board the way the page does, so that the real moves and changes run.
function Harness({ onOpen = vi.fn() }: { onOpen?: (cardId: string) => void }) {
  const { board, act: change, move, error, news } = useBoard("b1");
  return (
    <>
      <p role="status">{news}</p>
      {error && <p role="alert">{error}</p>}
      {board && <Lists board={board} whole={board} filtered={false} act={change} move={move} onOpen={onOpen} />}
    </>
  );
}

const card = (over: Partial<CardSummary> & { id: string; list_id: string; title: string }): CardSummary => ({
  due_at: null,
  due_done: false,
  label_ids: [],
  people_ids: [],
  checklist: { done: 0, total: 0 },
  comment_count: 0,
  file_count: 0,
  has_description: false,
  ...over,
});

const ada = { user_id: "u1", name: "Ada Lovelace", email: "ada@example.com", role: "member" as const };
const bob = { user_id: "u2", name: null, email: "bob@example.com", role: "viewer" as const };
const todo = { id: "l1", title: "To do" };
const doing = { id: "l2", title: "Doing" };
const done = { id: "l3", title: "Done" };
const hour = 3_600_000;

const cards = [
  card({ id: "a", list_id: "l1", title: "Write", label_ids: ["x"], people_ids: ["u1", "u2"], due_at: new Date(Date.now() - hour).toISOString(), checklist: { done: 2, total: 5 }, comment_count: 1, file_count: 2 }),
  card({ id: "b", list_id: "l1", title: "Test", comment_count: 2, file_count: 1 }),
  card({ id: "c", list_id: "l2", title: "Ship", due_at: new Date(Date.now() + 2 * hour).toISOString() }),
  card({ id: "d", list_id: "l3", title: "Thank", due_at: new Date(Date.now() + 5 * 24 * hour).toISOString(), due_done: true }),
];

const plan = (over: Partial<Board> = {}, shown = cards): Board => ({
  id: "b1",
  title: "Plan",
  colour: "blue",
  archived: false,
  template: false,
  shared: false,
  team_id: "t1",
  role: "member",
  lists: [todo, doing, done],
  labels: [{ id: "x", name: "Urgent", colour: "red" }],
  people: [ada, bob],
  cards: shown,
  ...over,
});

const empty = () => new Response(null, { status: 204 });
const refused = (status: number, detail: string) => () => json({ detail }, status);
const teamBoards = () => json([{ id: "b1", title: "Plan", colour: "blue", archived: false }]);

function board(answers: Board | Board[], routes: Parameters<typeof open>[1] = {}, onOpen = vi.fn()) {
  const list = Array.isArray(answers) ? answers : [answers];
  const calls = open(<Harness onOpen={onOpen} />, {
    "GET /api/boards/b1": list.map((item) => () => json(item)),
    "GET /api/teams/t1/boards": teamBoards,
    ...routes,
  });
  return { calls, onOpen };
}

const region = (name: string) => screen.getByRole("region", { name });
const sent = (calls: ReturnType<typeof open>) => calls.filter((call) => !call.route.startsWith("GET"));
const titlesIn = (name: string) => within(region(name)).getAllByRole("button", { name: /^(Write|Test|Ship|Thank)$/ }).map((item) => item.textContent);

const settle = () =>
  act(
    () =>
      new Promise<void>((resolve) => {
        setTimeout(resolve, 20);
      }),
  );

// Drag geometry: the lists area and its columns and cards, as fixed rectangles.
const layout = new Map<string, DOMRect>();
function fixed(left: number, top: number, right: number, bottom: number): DOMRect {
  return { left, top, right, bottom, width: right - left, height: bottom - top, x: left, y: top, toJSON: () => ({}) } as DOMRect;
}

beforeEach(() => {
  // A drag that ended by unmounting still swallows one click; that click must not reach this test.
  fireEvent.click(document.body);
  layout.clear();
  layout.set("Lists", fixed(0, 0, 300, 400));
  layout.set("l1", fixed(0, 0, 120, 400));
  layout.set("a", fixed(0, 40, 120, 90));
  layout.set("b", fixed(0, 100, 120, 150));
  layout.set("l2", fixed(140, 0, 260, 400));
  layout.set("c", fixed(140, 40, 260, 90));
  layout.set("l3", fixed(280, 0, 400, 400));
  layout.set("d", fixed(280, 40, 400, 90));
  vi.spyOn(Element.prototype, "getBoundingClientRect").mockImplementation(function (this: Element) {
    const key = this.getAttribute("data-card-id") ?? this.getAttribute("data-list-id") ?? "Lists";
    return layout.get(key) as DOMRect;
  });
  // jsdom has no active pointers, so the capture is checked by its call instead.
  vi.spyOn(Element.prototype, "setPointerCapture").mockImplementation(() => {});
});

afterEach(() => {
  vi.useRealTimers();
  Reflect.deleteProperty(document, "visibilityState");
});

const titleOf = (title: string) => screen.getByRole("button", { name: title });
const cardOf = (title: string) => titleOf(title).closest("li") as HTMLElement;
const press = (target: HTMLElement, x: number, y: number, init: object = {}) =>
  fireEvent.pointerDown(target, { clientX: x, clientY: y, pointerId: 1, pointerType: "mouse", button: 0, isPrimary: true, ...init });
const drag = (x: number, y: number, init: object = {}) => fireEvent.pointerMove(window, { clientX: x, clientY: y, pointerId: 1, pointerType: "mouse", ...init });
const release = (x: number, y: number, init: object = {}) => fireEvent.pointerUp(window, { clientX: x, clientY: y, pointerId: 1, pointerType: "mouse", ...init });
const sendsNothing = async (calls: ReturnType<typeof open>) => {
  await settle();
  expect(sent(calls)).toEqual([]);
};

test("shows each list with its cards in order", async () => {
  board(plan());
  expect(await screen.findByRole("heading", { name: "To do" })).toBeInTheDocument();
  expect(titlesIn("To do")).toEqual(["Write", "Test"]);
  expect(titlesIn("Doing")).toEqual(["Ship"]);
  expect(titlesIn("Done")).toEqual(["Thank"]);
});

test("the lists are one region that holds every list and its cards", async () => {
  board(plan());
  expect(await screen.findByRole("heading", { name: "To do" })).toBeInTheDocument();
  expect(within(region("Lists")).getByRole("region", { name: "Doing" })).toBeInTheDocument();
  expect(within(region("Lists")).getByRole("button", { name: "Ship" })).toBeInTheDocument();
});

test("a card shows its labels, due state, checklist, counts and people with names", async () => {
  board(plan());
  await screen.findByRole("heading", { name: "To do" });
  const write = cardOf("Write");
  expect(within(write).getByText("Urgent")).toBeInTheDocument();
  expect(within(write).getByText(/^Late /)).toBeInTheDocument();
  expect(within(write).getByText("2/5")).toBeInTheDocument();
  expect(within(write).getByText("2 of 5 checklist items done")).toBeInTheDocument();
  expect(within(write).getByText("1 comment")).toBeInTheDocument();
  expect(within(write).getByText("2 files")).toBeInTheDocument();
  expect(within(write).getByText("Ada Lovelace")).toBeInTheDocument();
  expect(within(write).getByText("bob@example.com")).toBeInTheDocument();
  expect(within(write).getByText("AL")).toBeInTheDocument();
  expect(within(cardOf("Ship")).getByText(/^Due soon /)).toBeInTheDocument();
  expect(within(cardOf("Thank")).getByText(/^Done /)).toBeInTheDocument();
  expect(within(cardOf("Test")).queryByText(/Late|Due|Done/)).toBeNull();
  expect(within(cardOf("Test")).getByText("2 comments")).toBeInTheDocument();
  expect(within(cardOf("Test")).getByText("1 file")).toBeInTheDocument();
});

test("a card that is due later says so", async () => {
  board(plan({}, [card({ id: "a", list_id: "l1", title: "Later", due_at: new Date(Date.now() + 5 * 24 * hour).toISOString() })]));
  expect(await screen.findByText(/^Due /)).toBeInTheDocument();
});

test("a card's title opens the card", async () => {
  const { onOpen } = board(plan());
  await userEvent.click(await screen.findByRole("button", { name: "Ship" }));
  expect(onOpen).toHaveBeenCalledWith("c");
});

test("a viewer sees the cards and no control that changes something", async () => {
  const { calls, onOpen } = board(plan({ role: "viewer" }));
  await screen.findByRole("heading", { name: "To do" });
  expect(screen.queryByRole("textbox")).toBeNull();
  expect(screen.queryByRole("button", { name: /^Actions for/ })).toBeNull();
  expect(screen.queryByRole("button", { name: /^Move / })).toBeNull();
  expect(screen.queryByRole("button", { name: "Add list" })).toBeNull();
  press(titleOf("Write"), 10, 60);
  drag(150, 200);
  release(150, 200);
  await sendsNothing(calls);
  await userEvent.click(titleOf("Ship"));
  expect(onOpen).toHaveBeenCalledWith("c");
});

test("adds a card, keeps the field focused and empty, and lets several be typed", async () => {
  const { calls } = board(plan(), { "POST /api/lists/l1/cards": () => json(card({ id: "n", list_id: "l1", title: "Deploy" }), 201) });
  await userEvent.click(within(await screen.findByRole("region", { name: "To do" })).getByRole("button", { name: "Add a card" }));
  const field = await screen.findByRole("textbox", { name: "Title of a new card in To do" });
  await userEvent.type(field, "Deploy");
  await userEvent.click(within(region("To do")).getByRole("button", { name: "Add card" }));
  await waitFor(() => expect(sent(calls)).toEqual([expect.objectContaining({ route: "POST /api/lists/l1/cards", body: { title: "Deploy" } })]));
  await waitFor(() => expect(field).toHaveFocus());
  expect(field).toHaveValue("");
  await userEvent.type(field, "Announce");
  await userEvent.click(within(region("To do")).getByRole("button", { name: "Add card" }));
  await waitFor(() => expect(sent(calls)).toHaveLength(2));
  expect(sent(calls)[1]).toMatchObject({ body: { title: "Announce" } });
});

test("Done shuts the field for a card, and for a list, and the button to add comes back", async () => {
  board(plan());
  await userEvent.click(within(await screen.findByRole("region", { name: "To do" })).getByRole("button", { name: "Add a card" }));
  await userEvent.click(within(region("To do")).getByRole("button", { name: "Done" }));
  expect(screen.queryByRole("textbox", { name: "Title of a new card in To do" })).toBeNull();
  expect(within(region("To do")).getByRole("button", { name: "Add a card" })).toBeInTheDocument();
  await userEvent.click(await screen.findByRole("button", { name: "Add a list" }));
  await userEvent.click(screen.getByRole("button", { name: "Done" }));
  expect(screen.queryByRole("textbox", { name: "Title of the new list" })).toBeNull();
  expect(screen.getByRole("button", { name: "Add a list" })).toBeInTheDocument();
});

test("a card that cannot be added says why and keeps its text", async () => {
  board(plan(), { "POST /api/lists/l1/cards": refused(409, "This list is archived.") });
  await userEvent.click(within(await screen.findByRole("region", { name: "To do" })).getByRole("button", { name: "Add a card" }));
  const field = await screen.findByRole("textbox", { name: "Title of a new card in To do" });
  await userEvent.type(field, "Deploy");
  await userEvent.click(within(region("To do")).getByRole("button", { name: "Add card" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("This list is archived.");
  expect(field).toHaveValue("Deploy");
});

test("adds a list at the end of the board", async () => {
  const { calls } = board(plan(), { "POST /api/boards/b1/lists": () => json({ id: "l9", title: "Review" }, 201) });
  await userEvent.click(await screen.findByRole("button", { name: "Add a list" }));
  await userEvent.type(await screen.findByRole("textbox", { name: "Title of the new list" }), "Review");
  await userEvent.click(screen.getByRole("button", { name: "Add list" }));
  await waitFor(() => expect(sent(calls)).toEqual([expect.objectContaining({ route: "POST /api/boards/b1/lists", body: { title: "Review" } })]));
});

test("a list that cannot be added says why", async () => {
  board(plan(), { "POST /api/boards/b1/lists": refused(409, "A board holds 100 lists.") });
  await userEvent.click(await screen.findByRole("button", { name: "Add a list" }));
  await userEvent.type(await screen.findByRole("textbox", { name: "Title of the new list" }), "Review");
  await userEvent.click(screen.getByRole("button", { name: "Add list" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("A board holds 100 lists.");
});

test("the Actions button of a list and the Move button of a card are named for a keyboard and a screen reader", async () => {
  board(plan());
  expect(await screen.findByRole("button", { name: "Actions for To do" })).toBeInTheDocument();
  expect(within(cardOf("Write")).getByRole("button", { name: "Move Write" })).toBeInTheDocument();
});

test("renames a list from its menu", async () => {
  const { calls } = board(plan(), { "POST /api/lists/l1": () => empty() });
  await userEvent.click(await screen.findByRole("button", { name: "Actions for To do" }));
  const name = screen.getByRole("textbox", { name: "Name of the list" });
  expect(name).toHaveValue("To do");
  await userEvent.clear(name);
  await userEvent.type(name, "Next");
  await userEvent.click(screen.getByRole("button", { name: "Save the name" }));
  await waitFor(() => expect(sent(calls)).toEqual([expect.objectContaining({ route: "POST /api/lists/l1", body: { title: "Next" } })]));
});

test("a list whose rename fails says why", async () => {
  board(plan(), { "POST /api/lists/l1": refused(422, "title: Use 200 characters or fewer.") });
  await userEvent.click(await screen.findByRole("button", { name: "Actions for To do" }));
  await userEvent.click(screen.getByRole("button", { name: "Save the name" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("Use 200 characters or fewer.");
});

test("moves a list left in front of the list to its left", async () => {
  const { calls } = board(plan(), { "POST /api/lists/l2/move": () => empty() });
  await userEvent.click(await screen.findByRole("button", { name: "Actions for Doing" }));
  await userEvent.click(screen.getByRole("button", { name: "Move left" }));
  await waitFor(() => expect(sent(calls)).toEqual([expect.objectContaining({ route: "POST /api/lists/l2/move", body: { before: "l1" } })]));
});

test("moves a list right in front of the list after the next, or to the end", async () => {
  const { calls } = board(plan(), { "POST /api/lists/l1/move": () => empty(), "POST /api/lists/l2/move": () => empty() });
  await userEvent.click(await screen.findByRole("button", { name: "Actions for To do" }));
  await userEvent.click(screen.getByRole("button", { name: "Move right" }));
  await waitFor(() => expect(sent(calls)).toHaveLength(1));
  expect(sent(calls)[0]).toMatchObject({ route: "POST /api/lists/l1/move", body: { before: "l3" } });
  await userEvent.click(screen.getByRole("button", { name: "Actions for Doing" }));
  await userEvent.click(within(region("Doing")).getByRole("button", { name: "Move right" }));
  await waitFor(() => expect(sent(calls)).toHaveLength(2));
  expect(sent(calls)[1]).toMatchObject({ route: "POST /api/lists/l2/move", body: { before: null } });
});

test("a list that cannot move says why", async () => {
  board(plan(), { "POST /api/lists/l1/move": refused(409, "Changed meanwhile.") });
  await userEvent.click(await screen.findByRole("button", { name: "Actions for To do" }));
  await userEvent.click(screen.getByRole("button", { name: "Move right" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("Changed meanwhile.");
});

test("the first list cannot move left and the last cannot move right", async () => {
  board(plan());
  await userEvent.click(await screen.findByRole("button", { name: "Actions for To do" }));
  expect(screen.getByRole("button", { name: "Move left" })).toBeDisabled();
  await userEvent.click(screen.getByRole("button", { name: "Actions for Done" }));
  expect(within(region("Done")).getByRole("button", { name: "Move right" })).toBeDisabled();
});

test("archives a list, and says why when that fails", async () => {
  const { calls } = board(plan(), { "POST /api/lists/l2": [() => empty(), refused(409, "Changed meanwhile.")] });
  await userEvent.click(await screen.findByRole("button", { name: "Actions for Doing" }));
  await userEvent.click(screen.getByRole("button", { name: "Archive the list" }));
  await waitFor(() => expect(sent(calls)).toEqual([expect.objectContaining({ route: "POST /api/lists/l2", body: { archived: true } })]));
  await userEvent.click(screen.getByRole("button", { name: "Archive the list" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("Changed meanwhile.");
});

test("a card's Move control opens the move form, and moves the card", async () => {
  const { calls } = board(plan(), { "POST /api/cards/a/move": () => empty() });
  await userEvent.click(await screen.findByRole("button", { name: "Move Write" }));
  await userEvent.selectOptions(screen.getByRole("combobox", { name: "List" }), "l2");
  await userEvent.click(screen.getByRole("button", { name: "Move" }));
  await waitFor(() => expect(sent(calls)).toEqual([expect.objectContaining({ route: "POST /api/cards/a/move", body: { list_id: "l2", before: null } })]));
  expect(await screen.findByRole("status")).toHaveTextContent("Moved the card.");
});

test("a card's move that fails says why", async () => {
  board(plan(), { "POST /api/cards/a/move": refused(409, "The board is full.") });
  await userEvent.click(await screen.findByRole("button", { name: "Move Write" }));
  await userEvent.click(screen.getByRole("button", { name: "Move" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("The board is full.");
});

test("a mouse drag moves the card to the list and place where the pointer is let go", async () => {
  const { calls } = board(plan(), { "POST /api/cards/a/move": () => empty() });
  await screen.findByRole("heading", { name: "To do" });
  press(titleOf("Write"), 10, 60);
  drag(12, 62);
  expect(screen.queryByText("Drop here")).toBeNull();
  drag(150, 200);
  expect(within(region("Doing")).getByText("Drop here")).toBeInTheDocument();
  release(150, 200);
  await waitFor(() => expect(sent(calls)).toEqual([expect.objectContaining({ route: "POST /api/cards/a/move", body: { list_id: "l2", before: null } })]));
});

test("the place shows in front of the card the pointer is above", async () => {
  board(plan());
  await screen.findByRole("heading", { name: "To do" });
  press(titleOf("Write"), 10, 60);
  drag(150, 50);
  const items = within(region("Doing")).getAllByRole("listitem");
  expect(items[0]).toHaveTextContent("Drop here");
  expect(items[1]).toHaveTextContent("Ship");
});

test("a mouse that moves less than 5 pixels is a click, which opens the card", async () => {
  const { calls, onOpen } = board(plan(), { "POST /api/cards/a/move": () => empty() });
  await screen.findByRole("heading", { name: "To do" });
  press(titleOf("Write"), 10, 60);
  drag(13, 60);
  release(13, 60);
  fireEvent.click(titleOf("Write"));
  expect(onOpen).toHaveBeenCalledWith("a");
  await sendsNothing(calls);
  expect(vi.mocked(Element.prototype.setPointerCapture)).not.toHaveBeenCalled();
});

test("the pointer is taken only once the drag starts", async () => {
  board(plan(), { "POST /api/cards/a/move": () => empty() });
  await screen.findByRole("heading", { name: "To do" });
  press(titleOf("Write"), 10, 60);
  expect(vi.mocked(Element.prototype.setPointerCapture)).not.toHaveBeenCalled();
  drag(150, 200);
  expect(vi.mocked(Element.prototype.setPointerCapture)).toHaveBeenCalledWith(1);
  release(150, 200);
});

test("after a drag the click that follows does not open the card, and a later click does", async () => {
  const { onOpen } = board(plan(), { "POST /api/cards/a/move": () => empty() });
  await screen.findByRole("heading", { name: "To do" });
  press(titleOf("Write"), 10, 60);
  drag(150, 200);
  release(150, 200);
  fireEvent.click(titleOf("Write"));
  expect(onOpen).not.toHaveBeenCalled();
  await settle();
  fireEvent.click(titleOf("Write"));
  expect(onOpen).toHaveBeenCalledTimes(1);
});

test("a dragged card whose move fails says why, and goes back to its list", async () => {
  board(plan(), { "POST /api/cards/a/move": refused(409, "The board is full.") });
  await screen.findByRole("heading", { name: "To do" });
  press(titleOf("Write"), 10, 60);
  drag(150, 200);
  release(150, 200);
  expect(await screen.findByRole("alert")).toHaveTextContent("The board is full.");
  expect(within(region("To do")).getByRole("button", { name: "Write" })).toBeInTheDocument();
  expect(within(region("Doing")).queryByRole("button", { name: "Write" })).toBeNull();
});

test("a right click does not start a drag", async () => {
  const { calls } = board(plan(), { "POST /api/cards/a/move": () => empty() });
  await screen.findByRole("heading", { name: "To do" });
  press(titleOf("Write"), 10, 60, { button: 2 });
  drag(150, 200);
  release(150, 200);
  await sendsNothing(calls);
});

test("a press on a control inside a card, such as the move form, does not start a drag", async () => {
  const { calls } = board(plan(), { "POST /api/cards/a/move": () => empty() });
  await userEvent.click(await screen.findByRole("button", { name: "Move Write" }));
  const list = screen.getByRole("combobox", { name: "List" });
  press(list, 10, 60);
  drag(150, 200);
  release(150, 200);
  await sendsNothing(calls);
});

test("another pointer and any key but Escape do not move, drop or end the drag", async () => {
  const { calls } = board(plan(), { "POST /api/cards/a/move": () => empty() });
  await screen.findByRole("heading", { name: "To do" });
  press(titleOf("Write"), 10, 60);
  drag(20, 60);
  fireEvent.pointerMove(window, { clientX: 150, clientY: 200, pointerId: 2 });
  fireEvent.pointerCancel(window, { pointerId: 2 });
  fireEvent.keyDown(window, { key: "a" });
  fireEvent.pointerUp(window, { clientX: 150, clientY: 200, pointerId: 2 });
  await sendsNothing(calls);
  drag(150, 200);
  release(150, 200);
  await waitFor(() => expect(sent(calls)).toEqual([expect.objectContaining({ route: "POST /api/cards/a/move", body: { list_id: "l2", before: null } })]));
});

test("Escape cancels a drag", async () => {
  const { calls } = board(plan(), { "POST /api/cards/a/move": () => empty() });
  await screen.findByRole("heading", { name: "To do" });
  press(titleOf("Write"), 10, 60);
  drag(150, 200);
  fireEvent.keyDown(window, { key: "Escape" });
  release(150, 200);
  await sendsNothing(calls);
});

test("a cancelled pointer ends a drag without a move", async () => {
  const { calls } = board(plan(), { "POST /api/cards/a/move": () => empty() });
  await screen.findByRole("heading", { name: "To do" });
  press(titleOf("Write"), 10, 60);
  drag(150, 200);
  fireEvent.pointerCancel(window, { pointerId: 1 });
  release(150, 200);
  await sendsNothing(calls);
});

test("letting go outside every list sends nothing", async () => {
  const { calls } = board(plan(), { "POST /api/cards/a/move": () => empty() });
  await screen.findByRole("heading", { name: "To do" });
  press(titleOf("Write"), 10, 60);
  drag(150, 500);
  release(150, 500);
  await sendsNothing(calls);
});

test("letting go where the card already is sends nothing", async () => {
  const { calls } = board(plan(), { "POST /api/cards/a/move": () => empty() });
  await screen.findByRole("heading", { name: "To do" });
  press(titleOf("Write"), 10, 60);
  drag(50, 70);
  release(50, 70);
  await sendsNothing(calls);
});

test("a finger that moves before its hold is swiping, so no drag starts", async () => {
  const { calls } = board(plan(), { "POST /api/cards/a/move": () => empty() });
  await screen.findByRole("heading", { name: "To do" });
  vi.useFakeTimers();
  press(titleOf("Write"), 10, 60, { pointerType: "touch" });
  act(() => vi.advanceTimersByTime(100));
  drag(30, 60, { pointerType: "touch" });
  act(() => vi.advanceTimersByTime(300));
  drag(150, 200, { pointerType: "touch" });
  release(150, 200, { pointerType: "touch" });
  vi.useRealTimers();
  await sendsNothing(calls);
});

test("a finger that holds still for 300 ms drags the card, and the page does not scroll under it", async () => {
  const { calls } = board(plan(), { "POST /api/cards/a/move": () => empty() });
  const area = await screen.findByRole("region", { name: "Lists" });
  vi.useFakeTimers();
  press(titleOf("Write"), 10, 60, { pointerType: "touch" });
  act(() => vi.advanceTimersByTime(299));
  expect(vi.mocked(Element.prototype.setPointerCapture)).not.toHaveBeenCalled();
  expect(fireEvent.touchMove(area, { touches: [] })).toBe(true);
  act(() => vi.advanceTimersByTime(1));
  expect(vi.mocked(Element.prototype.setPointerCapture)).toHaveBeenCalledWith(1);
  expect(fireEvent.touchMove(area, { touches: [] })).toBe(false);
  drag(150, 200, { pointerType: "touch" });
  release(150, 200, { pointerType: "touch" });
  expect(fireEvent.touchMove(area, { touches: [] })).toBe(true);
  vi.useRealTimers();
  await waitFor(() => expect(sent(calls)).toEqual([expect.objectContaining({ route: "POST /api/cards/a/move", body: { list_id: "l2", before: null } })]));
});

test("the lists stop a touch from scrolling the page only while a card is dragged", async () => {
  board(plan());
  const area = await screen.findByRole("region", { name: "Lists" });
  expect(fireEvent.touchMove(area, { touches: [] })).toBe(true);
  press(titleOf("Write"), 10, 60, { pointerType: "touch" });
  expect(fireEvent.touchMove(area, { touches: [] })).toBe(true);
  release(10, 60, { pointerType: "touch" });
});

test("a finger that holds a card keeps the browser's menu off, and a mouse press does not", async () => {
  board(plan(), { "POST /api/cards/a/move": () => empty() });
  await screen.findByRole("heading", { name: "To do" });
  press(titleOf("Write"), 10, 60);
  expect(fireEvent.contextMenu(titleOf("Write"))).toBe(true);
  release(10, 60);
  vi.useFakeTimers();
  press(titleOf("Write"), 10, 60, { pointerType: "touch" });
  expect(fireEvent.contextMenu(titleOf("Write"))).toBe(false);
  act(() => vi.advanceTimersByTime(300));
  expect(fireEvent.contextMenu(titleOf("Write"))).toBe(false);
  release(10, 60, { pointerType: "touch" });
  vi.useRealTimers();
  expect(fireEvent.contextMenu(titleOf("Write"))).toBe(true);
});

test("the lists remove their touch listener when they unmount", async () => {
  board(plan());
  const area = await screen.findByRole("region", { name: "Lists" });
  const removed = vi.spyOn(area, "removeEventListener");
  cleanup();
  expect(removed).toHaveBeenCalledWith("touchmove", expect.any(Function));
});

test("every window listener a drag adds is removed when the drag ends", async () => {
  const addWindow = vi.spyOn(window, "addEventListener");
  const removeWindow = vi.spyOn(window, "removeEventListener");
  board(plan(), { "POST /api/cards/a/move": () => empty() });
  await screen.findByRole("heading", { name: "To do" });
  press(titleOf("Write"), 10, 60);
  drag(150, 200);
  release(150, 200);
  const names = ["pointermove", "pointerup", "pointercancel", "keydown"];
  for (const name of names) {
    const added = addWindow.mock.calls.filter(([type]) => type === name).map(([, listener]) => listener);
    expect(added.length).toBeGreaterThan(0);
    for (const listener of added) expect(removeWindow).toHaveBeenCalledWith(name, listener);
  }
});

test("unmounting in the middle of a drag removes its listeners", async () => {
  const removeWindow = vi.spyOn(window, "removeEventListener");
  board(plan());
  await screen.findByRole("heading", { name: "To do" });
  press(titleOf("Write"), 10, 60);
  drag(150, 200);
  cleanup();
  expect(removeWindow.mock.calls.map(([type]) => type)).toEqual(expect.arrayContaining(["pointermove", "pointerup", "pointercancel", "keydown"]));
});

test("the lists scroll sideways when the pointer is near the right or left edge", async () => {
  board(plan());
  await screen.findByRole("heading", { name: "To do" });
  vi.useFakeTimers();
  const area = screen.getByRole("region", { name: "Lists" });
  Object.defineProperty(area, "scrollLeft", { configurable: true, writable: true, value: 0 });
  press(titleOf("Write"), 10, 60);
  drag(20, 60);
  drag(290, 60);
  act(() => vi.advanceTimersByTime(32));
  expect(area.scrollLeft).toBe(24);
  drag(10, 60);
  act(() => vi.advanceTimersByTime(16));
  expect(area.scrollLeft).toBe(12);
  release(10, 60);
  vi.useRealTimers();
});

test("the lists do not scroll while the pointer is away from both edges, and scroll exactly at each edge", async () => {
  board(plan());
  await screen.findByRole("heading", { name: "To do" });
  vi.useFakeTimers({ toFake: ["setInterval", "clearInterval", "setTimeout", "clearTimeout"] });
  const area = screen.getByRole("region", { name: "Lists" });
  Object.defineProperty(area, "scrollLeft", { configurable: true, writable: true, value: 100 });
  press(titleOf("Write"), 10, 60);
  drag(150, 60);
  act(() => vi.advanceTimersByTime(48));
  expect(area.scrollLeft).toBe(100);
  drag(10, 60);
  act(() => vi.advanceTimersByTime(32));
  expect(area.scrollLeft).toBe(76);
  drag(290, 60);
  act(() => vi.advanceTimersByTime(32));
  expect(area.scrollLeft).toBe(100);
  drag(150, 60);
  act(() => vi.advanceTimersByTime(48));
  expect(area.scrollLeft).toBe(100);
  release(150, 60);
  vi.useRealTimers();
});

test("a live reading that takes the dragged card away ends the drag", async () => {
  Object.defineProperty(document, "visibilityState", { configurable: true, get: () => "visible" });
  const without = plan({}, cards.filter((item) => item.id !== "a"));
  const { calls } = board([plan(), without], { "POST /api/cards/a/move": () => empty() });
  await screen.findByRole("heading", { name: "To do" });
  press(titleOf("Write"), 10, 60);
  drag(150, 200);
  document.dispatchEvent(new Event("visibilitychange"));
  await waitFor(() => expect(screen.queryByRole("button", { name: "Write" })).toBeNull());
  release(150, 200);
  await sendsNothing(calls);
});

test("a card dragged to the top of another list lands in front of that list's first card", async () => {
  const { calls } = board(plan(), { "POST /api/cards/b/move": () => empty() });
  await screen.findByRole("heading", { name: "To do" });
  press(titleOf("Test"), 10, 110);
  drag(150, 50);
  release(150, 50);
  await waitFor(() => expect(sent(calls)).toEqual([expect.objectContaining({ route: "POST /api/cards/b/move", body: { list_id: "l2", before: "c" } })]));
});

test("a card dragged out of the last list lands at the end of another list", async () => {
  const { calls } = board(plan(), { "POST /api/cards/d/move": () => empty() });
  await screen.findByRole("heading", { name: "Done" });
  press(titleOf("Thank"), 300, 60);
  drag(150, 200);
  release(150, 200);
  await waitFor(() => expect(sent(calls)).toEqual([expect.objectContaining({ route: "POST /api/cards/d/move", body: { list_id: "l2", before: null } })]));
});

test("a board with no lists still offers a place to add one", async () => {
  open(<Lists board={plan({ lists: [] }, [])} whole={plan({ lists: [] }, [])} filtered={false} act={async () => true} move={async () => ""} onOpen={() => {}} />);
  await userEvent.click(await screen.findByRole("button", { name: "Add a list" }));
  expect(await screen.findByRole("textbox", { name: "Title of the new list" })).toBeInTheDocument();
});

test("after a list is archived, the focus goes to the lists, since the list's menu is gone", async () => {
  board([plan(), plan({ lists: [todo, done] })], { "POST /api/lists/l2": () => empty() });
  await userEvent.click(await screen.findByRole("button", { name: "Actions for Doing" }));
  await userEvent.click(screen.getByRole("button", { name: "Archive the list" }));
  await waitFor(() => expect(region("Lists")).toHaveFocus());
  expect(screen.queryByRole("region", { name: "Doing" })).toBeNull();
});

test("a list that cannot be archived keeps the focus on its menu", async () => {
  board(plan(), { "POST /api/lists/l2": refused(409, "Changed meanwhile.") });
  await userEvent.click(await screen.findByRole("button", { name: "Actions for Doing" }));
  await userEvent.click(screen.getByRole("button", { name: "Archive the list" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("Changed meanwhile.");
  expect(region("Lists")).not.toHaveFocus();
});

test("archiving a list says it can be brought back from the Archive view", async () => {
  board(plan(), { "POST /api/lists/l2": () => empty() });
  await userEvent.click(await screen.findByRole("button", { name: "Actions for Doing" }));
  await userEvent.click(screen.getByRole("button", { name: "Archive the list" }));
  expect(await screen.findByRole("status")).toHaveTextContent("Archived the list. It can be brought back from the Archive view.");
});

test("the initials of a person are hidden from a reader, whose name is still read out", async () => {
  board(plan());
  await screen.findByRole("heading", { name: "To do" });
  expect(within(cardOf("Write")).getByText("AL")).toHaveAttribute("aria-hidden", "true");
  expect(within(cardOf("Write")).getByText("Ada Lovelace", { selector: ".sr-only" })).toBeInTheDocument();
});

test("a press on the Move button does not start a drag", async () => {
  const { calls } = board(plan(), { "POST /api/cards/a/move": () => empty() });
  await screen.findByRole("heading", { name: "To do" });
  press(screen.getByRole("button", { name: "Move Write" }), 10, 60);
  drag(150, 200);
  release(150, 200);
  await sendsNothing(calls);
  expect(vi.mocked(Element.prototype.setPointerCapture)).not.toHaveBeenCalled();
});

test("a press anywhere in the Move form does not start a drag", async () => {
  const { calls } = board(plan(), { "POST /api/cards/a/move": () => empty() });
  await userEvent.click(await screen.findByRole("button", { name: "Move Write" }));
  press(screen.getByRole("form", { name: "Move the card" }), 10, 60);
  drag(150, 200);
  release(150, 200);
  await sendsNothing(calls);
});

test("a dragged card's title follows the pointer in a panel that nothing can click or read", async () => {
  board(plan(), { "POST /api/cards/a/move": () => empty() });
  await screen.findByRole("heading", { name: "To do" });
  press(titleOf("Write"), 10, 60);
  drag(150, 200);
  const panel = screen.getByText("Write", { selector: "[aria-hidden='true']" });
  expect(panel).toHaveClass("pointer-events-none");
  expect(panel.style.transform).toBe("translate(162px, 212px)");
  drag(160, 210);
  expect(panel.style.transform).toBe("translate(172px, 222px)");
  release(160, 210);
  expect(panel).toHaveAttribute("hidden");
  expect(panel).toBeEmptyDOMElement();
});

test("a finger's panel is under the finger as soon as the hold ends", async () => {
  board(plan());
  await screen.findByRole("heading", { name: "To do" });
  vi.useFakeTimers();
  press(titleOf("Write"), 10, 60, { pointerType: "touch" });
  act(() => vi.advanceTimersByTime(300));
  const panel = screen.getByText("Write", { selector: "[aria-hidden='true']" });
  expect(panel.style.transform).toBe("translate(22px, 72px)");
  release(10, 60, { pointerType: "touch" });
  vi.useRealTimers();
});

test("a click 99 ms after a drag is still swallowed", async () => {
  const { onOpen } = board(plan());
  await screen.findByRole("heading", { name: "To do" });
  vi.useFakeTimers();
  press(titleOf("Write"), 10, 60);
  drag(50, 70);
  release(50, 70);
  act(() => vi.advanceTimersByTime(99));
  fireEvent.click(titleOf("Write"));
  vi.useRealTimers();
  expect(onOpen).not.toHaveBeenCalled();
});

test("a click 100 ms after a drag is no longer swallowed", async () => {
  const { onOpen } = board(plan());
  await screen.findByRole("heading", { name: "To do" });
  vi.useFakeTimers();
  press(titleOf("Write"), 10, 60);
  drag(50, 70);
  release(50, 70);
  act(() => vi.advanceTimersByTime(100));
  fireEvent.click(titleOf("Write"));
  vi.useRealTimers();
  expect(onOpen).toHaveBeenCalledWith("a");
});

test("a card that cannot be added gives its text back only when nothing new was typed meanwhile", async () => {
  let answer!: (response: Response) => void;
  board(plan(), { "POST /api/lists/l1/cards": () => new Promise<Response>((resolve) => (answer = resolve)) });
  await userEvent.click(within(await screen.findByRole("region", { name: "To do" })).getByRole("button", { name: "Add a card" }));
  const field = await screen.findByRole("textbox", { name: "Title of a new card in To do" });
  await userEvent.type(field, "Deploy");
  await userEvent.click(within(region("To do")).getByRole("button", { name: "Add card" }));
  await userEvent.type(field, "X");
  await act(async () => answer(json({ detail: "This list is archived." }, 409)));
  expect(await screen.findByRole("alert")).toHaveTextContent("This list is archived.");
  expect(field).toHaveValue("X");
});

test("after a move through the form, the card's Move control has focus, also when the card went to another list", async () => {
  const moved = plan({}, cards.map((item) => (item.id === "a" ? { ...item, list_id: "l2" } : item)));
  board([plan(), moved], { "POST /api/cards/a/move": () => empty() });
  await userEvent.click(await screen.findByRole("button", { name: "Move Write" }));
  await userEvent.selectOptions(screen.getByRole("combobox", { name: "List" }), "l2");
  await userEvent.click(screen.getByRole("button", { name: "Move" }));
  await waitFor(() => expect(within(region("Doing")).getByRole("button", { name: "Move Write" })).toHaveFocus());
});

test("after a move within its list, the card's Move control has focus", async () => {
  board(plan(), { "POST /api/cards/a/move": () => empty() });
  await userEvent.click(await screen.findByRole("button", { name: "Move Write" }));
  await userEvent.click(screen.getByRole("button", { name: "Move" }));
  await waitFor(() => expect(within(region("To do")).getByRole("button", { name: "Move Write" })).toHaveFocus());
});

test("when the move fails, the card is back and its Move control has focus", async () => {
  board(plan(), { "POST /api/cards/a/move": refused(409, "The board is full.") });
  await userEvent.click(await screen.findByRole("button", { name: "Move Write" }));
  await userEvent.click(screen.getByRole("button", { name: "Move" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("The board is full.");
  await waitFor(() => expect(within(region("To do")).getByRole("button", { name: "Move Write" })).toHaveFocus());
});

test("when the card went to another board, focus goes to the lists", async () => {
  const other = plan({ id: "b3", title: "Launch", lists: [{ id: "l9", title: "Backlog" }] }, []);
  board([plan(), plan({}, cards.filter((item) => item.id !== "a"))], {
    "POST /api/cards/a/move": () => empty(),
    "GET /api/teams/t1/boards": () => json([{ id: "b1", title: "Plan", colour: "blue", archived: false }, { id: "b3", title: "Launch", colour: "blue", archived: false }]),
    "GET /api/boards/b3": () => json(other),
  });
  await userEvent.click(await screen.findByRole("button", { name: "Move Write" }));
  await userEvent.selectOptions(screen.getByRole("combobox", { name: "Board" }), "b3");
  await screen.findByRole("option", { name: "Backlog" });
  await userEvent.click(screen.getByRole("button", { name: "Move" }));
  await waitFor(() => expect(region("Lists")).toHaveFocus());
});

test("focus that went elsewhere while the move was sent is left where it is", async () => {
  let answer!: (response: Response) => void;
  board(plan(), { "POST /api/cards/a/move": () => new Promise<Response>((resolve) => (answer = resolve)) });
  await userEvent.click(await screen.findByRole("button", { name: "Move Write" }));
  await userEvent.click(screen.getByRole("button", { name: "Move" }));
  await userEvent.click(screen.getByRole("button", { name: "Add a list" }));
  const title = screen.getByRole("textbox", { name: "Title of the new list" });
  title.focus();
  await act(async () => answer(new Response(null, { status: 204 })));
  await settle();
  expect(title).toHaveFocus();
});

test("the Move form offers every place of the whole list, not only the cards a filter shows", async () => {
  open(<Lists board={plan({}, cards.filter((item) => item.id !== "b"))} whole={plan()} filtered={false} act={async () => true} move={vi.fn(async () => "")} onOpen={() => {}} />, {
    "GET /api/teams/t1/boards": teamBoards,
  });
  await userEvent.click(await screen.findByRole("button", { name: "Move Write" }));
  const position = screen.getByRole("combobox", { name: "Position" });
  expect([...position.querySelectorAll("option")].map((option) => option.value)).toEqual(["1", "2"]);
  expect(position).toHaveValue("1");
});

test("a card dropped at the end of a list sends no place when the filter hides cards", async () => {
  const move = vi.fn(async () => "");
  open(<Lists board={plan({}, cards.filter((item) => item.id !== "b"))} whole={plan()} filtered={false} act={async () => true} move={move} onOpen={() => {}} />);
  await screen.findByRole("button", { name: "Ship" });
  press(titleOf("Ship"), 150, 60);
  drag(50, 300);
  release(50, 300);
  expect(move).toHaveBeenCalledWith("c", "l1", null);
});
