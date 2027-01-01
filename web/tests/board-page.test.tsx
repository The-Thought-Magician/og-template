import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { expect, test, vi } from "vitest";
import BoardPage from "@/app/boards/[id]/page";
import type { Archived, Board, CardSummary } from "@/lib/api";
import { DOTS } from "@/lib/boards";
import { router, url } from "./navigation";
import { SessionProvider } from "@/components/session";
import { Boundary, config, json, notFoundDigest, open, serve, signedOut, user } from "./server";

// The card dialog is built elsewhere; the page only needs to open it and close it.
vi.mock("@/components/boards/card-dialog", async () => {
  const { createElement } = await import("react");
  return {
    CardDialog: ({ cardId, onClose }: { cardId: string; onClose: () => void }) =>
      createElement("section", { "aria-label": "Card stand-in" }, createElement("p", null, `Open card ${cardId}`), createElement("button", { onClick: onClose }, "Close the stand-in")),
  };
});

// The table and the calendar are built elsewhere; the page only needs to pass them the cards and open one.
vi.mock("@/components/boards/table", async () => {
  const { createElement } = await import("react");
  return {
    TableView: ({ board, onOpen }: { board: Board; onOpen: (cardId: string) => void }) =>
      createElement("section", { "aria-label": "Table stand-in" }, board.cards.map((item) => createElement("button", { key: item.id, onClick: () => onOpen(item.id) }, item.title))),
  };
});

vi.mock("@/components/boards/calendar", async () => {
  const { createElement } = await import("react");
  return {
    CalendarView: ({ board, onOpen }: { board: Board; onOpen: (cardId: string) => void }) =>
      createElement("section", { "aria-label": "Calendar stand-in" }, board.cards.map((item) => createElement("button", { key: item.id, onClick: () => onOpen(item.id) }, item.title))),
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
const defaults = (routes: Routes): Routes => ({
  "GET /api/config": on,
  "GET /api/boards/i1": () => json(plan),
  "GET /api/teams/t1/boards": teamBoards,
  "GET /api/boards/i1/archive?offset=0": () => json([]),
  ...routes,
});
const page = (routes: Routes = {}) => open(<BoardPage />, defaults(routes));
/** The page as `page` renders it, but the render is kept, so that the address can change under the same page, as Back and Forward do. */
function mounted(routes: Routes = {}) {
  serve({ "GET /api/auth/me": () => json(user), ...defaults(routes) });
  const shown = render(
    <SessionProvider>
      <BoardPage />
    </SessionProvider>,
  );
  return (search: string) => {
    Object.assign(url, { search });
    shown.rerender(
      <SessionProvider>
        <BoardPage />
      </SessionProvider>,
    );
  };
}
const view = (name: string) => screen.findByRole("link", { name });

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

test("the automations view shows nothing until the board is read", async () => {
  Object.assign(url, { search: "view=automations" });
  page({ "GET /api/config": () => json({ ...config, boards: true, automations: true }), "GET /api/boards/i1": () => new Promise<Response>(() => {}) });
  expect(screen.getByText("Loading")).toBeInTheDocument();
  expect(await screen.findByRole("link", { name: "Automations" })).toHaveAttribute("aria-current", "page");
  expect(screen.queryByRole("region", { name: "Lists" })).toBeNull();
});

test("the automations view shows the board's automations once it is read", async () => {
  Object.assign(url, { search: "view=automations" });
  page({ "GET /api/config": () => json({ ...config, boards: true, automations: true }) });
  expect(await screen.findByRole("region", { name: "Automations" })).toBeInTheDocument();
  expect(screen.queryByRole("region", { name: "Lists" })).toBeNull();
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

test("closing a card that this page opened goes Back, so the entry it pushed is not left behind", async () => {
  const address = mounted();
  await userEvent.click(await screen.findByRole("button", { name: "Write" }));
  expect(router.push).toHaveBeenCalledWith("/boards/i1?card=a");
  address("card=a");
  await userEvent.click(await screen.findByRole("button", { name: "Close the stand-in" }));
  expect(router.back).toHaveBeenCalledTimes(1);
  expect(router.replace).not.toHaveBeenCalled();
});

test("after Back and Forward, a card this page opened still closes Back", async () => {
  const address = mounted();
  await userEvent.click(await screen.findByRole("button", { name: "Write" }));
  address("card=a");
  expect(await screen.findByText("Open card a")).toBeInTheDocument();
  address("");
  expect(screen.queryByText("Open card a")).toBeNull();
  address("card=a");
  await userEvent.click(await screen.findByRole("button", { name: "Close the stand-in" }));
  expect(router.back).toHaveBeenCalledTimes(1);
  expect(router.replace).not.toHaveBeenCalled();
});

test("a card that came from a link closes with replace, not Back", async () => {
  Object.assign(url, { search: "card=a" });
  page();
  await userEvent.click(await screen.findByRole("button", { name: "Close the stand-in" }));
  expect(router.replace).toHaveBeenCalledWith("/boards/i1");
  expect(router.back).not.toHaveBeenCalled();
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

test("shows the board's colour as a swatch in the head row", async () => {
  page();
  const title = await screen.findByRole("heading", { level: 1, name: "Plan" });
  const swatch = title.parentElement!.querySelector("span[aria-hidden='true']");
  expect(swatch).toHaveClass(DOTS.blue);
});

test("says that an archived board is archived", async () => {
  page({ "GET /api/boards/i1": () => json({ ...plan, archived: true }) });
  expect(await screen.findByText("This board is archived.")).toBeInTheDocument();
});

test("says that a template is a template", async () => {
  page({ "GET /api/boards/i1": () => json({ ...plan, template: true }) });
  expect(await screen.findByText("This board is a template. New boards can start from it.")).toBeInTheDocument();
});

test("links to the views, and marks the one that is open", async () => {
  page();
  expect(await view("Lists")).toHaveAttribute("aria-current", "page");
  expect(await view("Lists")).toHaveAttribute("href", "/boards/i1");
  expect(await view("Table")).toHaveAttribute("href", "/boards/i1?view=table");
  expect(await view("Table")).not.toHaveAttribute("aria-current");
  expect(await view("Calendar")).toHaveAttribute("href", "/boards/i1?view=calendar");
  expect(await view("Rules")).toHaveAttribute("href", "/boards/i1?view=rules");
  expect(await view("Archive")).toHaveAttribute("href", "/boards/i1?view=archive");
  expect(await view("Settings")).toHaveAttribute("href", "/boards/i1?view=settings");
});

test("the address picks the view, and a view it does not know shows the lists", async () => {
  Object.assign(url, { search: "view=table" });
  page();
  expect(await screen.findByRole("region", { name: "Table stand-in" })).toHaveTextContent("Write");
  expect(screen.queryByRole("region", { name: "To do" })).toBeNull();
  expect(await view("Table")).toHaveAttribute("aria-current", "page");
});

test("the filter and the view are in one stack, below the views", async () => {
  page();
  const nav = await screen.findByRole("navigation", { name: "Views" });
  const lists = await screen.findByRole("region", { name: "Lists" });
  expect(lists.parentElement).toContainElement(await screen.findByRole("searchbox", { name: "Search titles" }));
  expect(lists.parentElement).not.toContainElement(nav);
});

test("the calendar view shows the calendar", async () => {
  Object.assign(url, { search: "view=calendar" });
  page();
  expect(await screen.findByRole("region", { name: "Calendar stand-in" })).toBeInTheDocument();
});

test("the rules view shows the rules", async () => {
  Object.assign(url, { search: "view=rules" });
  page({ "GET /api/boards/i1/rules": () => json([]) });
  expect(await screen.findByText("No rules yet.")).toBeInTheDocument();
  expect(await view("Rules")).toHaveAttribute("aria-current", "page");
});

test("a view it does not know shows the lists", async () => {
  Object.assign(url, { search: "view=nothing" });
  page();
  expect(await screen.findByRole("region", { name: "To do" })).toHaveTextContent("Write");
  expect(await view("Lists")).toHaveAttribute("aria-current", "page");
});

test("the filter stays when the view changes, and the table shows only the matching cards", async () => {
  page();
  await userEvent.type(await screen.findByRole("searchbox", { name: "Search titles" }), "ship");
  expect(screen.getByRole("region", { name: "Doing" })).toHaveTextContent("Ship");
  expect(screen.getByRole("region", { name: "To do" })).not.toHaveTextContent("Write");
  Object.assign(url, { search: "view=table" });
  await userEvent.type(screen.getByRole("searchbox", { name: "Search titles" }), "x{Backspace}");
  const table = screen.getByRole("region", { name: "Table stand-in" });
  expect(within(table).getByRole("button", { name: "Ship" })).toBeInTheDocument();
  expect(within(table).queryByRole("button", { name: "Write" })).toBeNull();
  expect(screen.getByRole("searchbox", { name: "Search titles" })).toHaveValue("ship");
});

test("adding a card while the filter is on says that the filter may hide it", async () => {
  page({ "POST /api/lists/l1/cards": () => json(card("n", "l1", "Deploy"), 201) });
  await userEvent.type(await screen.findByRole("searchbox", { name: "Search titles" }), "ship");
  await userEvent.click(within(screen.getByRole("region", { name: "To do" })).getByRole("button", { name: "Add a card" }));
  await userEvent.type(screen.getByRole("textbox", { name: "Title of a new card in To do" }), "Deploy");
  await userEvent.click(within(screen.getByRole("region", { name: "To do" })).getByRole("button", { name: "Add card" }));
  expect(await screen.findByText("Added the card. The filter may hide it.")).toBeInTheDocument();
});

test("adding a card with no filter says only that it was added", async () => {
  page({ "POST /api/lists/l1/cards": () => json(card("n", "l1", "Deploy"), 201) });
  await userEvent.click(within(await screen.findByRole("region", { name: "To do" })).getByRole("button", { name: "Add a card" }));
  await userEvent.type(screen.getByRole("textbox", { name: "Title of a new card in To do" }), "Deploy");
  await userEvent.click(within(screen.getByRole("region", { name: "To do" })).getByRole("button", { name: "Add card" }));
  expect(await screen.findByText("Added the card.")).toBeInTheDocument();
});

test("the filter is not there for the archive or the settings", async () => {
  Object.assign(url, { search: "view=archive" });
  page();
  expect(await screen.findByRole("region", { name: "Archive" })).toBeInTheDocument();
  expect(screen.queryByRole("searchbox", { name: "Search titles" })).toBeNull();
  Object.assign(url, { search: "view=settings" });
  page();
  expect(await screen.findByRole("region", { name: "Name and colour" })).toBeInTheDocument();
  expect(screen.queryByRole("searchbox", { name: "Search titles" })).toBeNull();
});

test("the settings are there for the board's members", async () => {
  Object.assign(url, { search: "view=settings" });
  page();
  expect(await screen.findByRole("textbox", { name: "Board name" })).toHaveValue("Plan");
});

test("a card opened from the archive keeps view=archive in the address, and so does closing it", async () => {
  Object.assign(url, { search: "view=archive" });
  const old: Archived = { kind: "card", id: "a", title: "Old note", list_id: "l1", archived_at: "2026-12-01T10:00:00Z" };
  page({ "GET /api/boards/i1/archive?offset=0": () => json([old]) });
  await userEvent.click(await screen.findByRole("button", { name: "Old note" }));
  expect(router.push).toHaveBeenCalledWith("/boards/i1?view=archive&card=a");
});

test("closing a card opened from the archive keeps view=archive in the address", async () => {
  Object.assign(url, { search: "card=a&view=archive" });
  page({ "GET /api/boards/i1/archive?offset=0": () => json([]) });
  await userEvent.click(await screen.findByRole("button", { name: "Close the stand-in" }));
  expect(router.replace).toHaveBeenCalledWith("/boards/i1?view=archive");
});

test("the news and the error stay at the top of the page while it scrolls", async () => {
  page({ "POST /api/cards/a/move": refused(409, "The board is full.") });
  await userEvent.click(await screen.findByRole("button", { name: "Move Write" }));
  await userEvent.click(screen.getByRole("button", { name: "Move" }));
  const failure = await screen.findByRole("alert");
  expect(failure.parentElement).toHaveClass("sticky", "top-0", "bg-background");
  expect(screen.getByRole("status").parentElement).toBe(failure.parentElement);
});
