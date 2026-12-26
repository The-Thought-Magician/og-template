import { act, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { expect, test, vi } from "vitest";
import { Archive } from "@/components/boards/archive";
import { useBoard } from "@/components/boards/use-board";
import type { Archived } from "@/lib/api";
import { json, open } from "./server";

// A harness reads the board the way the page does, so that the real changes and their reads run.
function Harness({ onOpen = vi.fn(), viewer = false }: { onOpen?: (cardId: string) => void; viewer?: boolean }) {
  const { board, version, act, error, news } = useBoard("b1");
  return (
    <>
      <p role="status">{news}</p>
      {error && <p role="alert">{error}</p>}
      {board && <Archive board={viewer ? { ...board, role: "viewer" } : board} version={version} act={act} onOpen={onOpen} />}
    </>
  );
}

const none = () => new Response(null, { status: 204 });
const refused = (status: number, detail: string) => () => json({ detail }, status);
const stamp = "2026-12-01T10:00:00Z";

const shown = {
  id: "b1",
  title: "Plan",
  colour: "blue",
  archived: false,
  team_id: "t1",
  role: "member",
  lists: [{ id: "l1", title: "To do" }],
  labels: [],
  people: [],
  cards: [],
};

const write: Archived = { kind: "card", id: "c1", title: "Write", list_id: "l1", archived_at: stamp };
const idea: Archived = { kind: "card", id: "c2", title: "Old idea", list_id: "l2", archived_at: stamp };
const doing: Archived = { kind: "list", id: "l2", title: "Doing", list_id: null, archived_at: stamp };
const rows = [write, idea, doing];

const page = (routes: Parameters<typeof open>[1] = {}, props: Parameters<typeof Harness>[0] = {}) =>
  open(<Harness {...props} />, {
    "GET /api/boards/b1": () => json(shown),
    "GET /api/boards/b1/archive?offset=0": () => json(rows),
    ...routes,
  });

test("says it is loading, then lists the archived lists and cards in the order it is sent", async () => {
  let send!: (response: Response) => void;
  const pending = new Promise<Response>((resolve) => {
    send = resolve;
  });
  page({ "GET /api/boards/b1/archive?offset=0": () => pending });
  await screen.findByText("Loading", { selector: "p" });
  await act(async () => send(json(rows)));
  const list = await screen.findByRole("list");
  const items = within(list).getAllByRole("listitem");
  expect(items).toHaveLength(3);
  expect(items[0]).toHaveTextContent("Write");
  expect(items[1]).toHaveTextContent("Old idea");
  expect(items[2]).toHaveTextContent("Doing");
  expect(screen.queryByText("Loading")).toBeNull();
});

test("says so when nothing is archived", async () => {
  page({ "GET /api/boards/b1/archive?offset=0": () => json([]) });
  expect(await screen.findByText("Nothing is archived.")).toBeInTheDocument();
});

test("says why the archive could not be read", async () => {
  page({ "GET /api/boards/b1/archive?offset=0": refused(500, "Try again later.") });
  expect(await screen.findByRole("alert")).toHaveTextContent("Try again later.");
});

test("an archive answer that comes late does not replace the newer archive", async () => {
  let send!: (response: Response) => void;
  const late = new Promise<Response>((resolve) => {
    send = resolve;
  });
  const calls = page({
    "POST /api/lists/l2": none,
    "POST /api/cards/c1": none,
    "GET /api/boards/b1/archive?offset=0": [() => json(rows), () => late, () => json([idea])],
  });
  await userEvent.click(await screen.findByRole("button", { name: "Bring back Doing" }));
  await waitFor(() => expect(calls.filter((call) => call.route === "GET /api/boards/b1/archive?offset=0")).toHaveLength(2));
  await userEvent.click(screen.getByRole("button", { name: "Bring back Write" }));
  expect(await screen.findByRole("button", { name: "Old idea" })).toBeInTheDocument();
  await act(async () => send(json(rows)));
  expect(screen.queryByRole("button", { name: "Bring back Write" })).toBeNull();
  expect(screen.queryByRole("button", { name: "Bring back Doing" })).toBeNull();
});

test("an archive error that comes late does not show over the newer archive", async () => {
  let fail!: (response: Response) => void;
  const late = new Promise<Response>((resolve) => {
    fail = resolve;
  });
  const calls = page({
    "POST /api/lists/l2": none,
    "POST /api/cards/c1": none,
    "GET /api/boards/b1/archive?offset=0": [() => json(rows), () => late, () => json([idea])],
  });
  await userEvent.click(await screen.findByRole("button", { name: "Bring back Doing" }));
  await waitFor(() => expect(calls.filter((call) => call.route === "GET /api/boards/b1/archive?offset=0")).toHaveLength(2));
  await userEvent.click(screen.getByRole("button", { name: "Bring back Write" }));
  expect(await screen.findByRole("button", { name: "Old idea" })).toBeInTheDocument();
  await act(async () => fail(json({ detail: "Try again later." }, 500)));
  expect(screen.queryByRole("alert")).toBeNull();
  expect(screen.getByRole("button", { name: "Old idea" })).toBeInTheDocument();
});

test("More shows the next page of 100 rows, and goes away when a page is short", async () => {
  const first = Array.from({ length: 100 }, (_, index) => ({ ...write, id: `n${index}`, title: `Note ${index}` }));
  const calls = page({
    "GET /api/boards/b1/archive?offset=0": () => json(first),
    "GET /api/boards/b1/archive?offset=100": () => json([{ ...write, id: "last", title: "Last one" }]),
  });
  await userEvent.click(await screen.findByRole("button", { name: "More" }));
  expect(await screen.findByText("Last one")).toBeInTheDocument();
  expect(screen.getByText("Note 0")).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "More" })).toBeNull();
  expect(calls.filter((call) => call.route === "GET /api/boards/b1/archive?offset=100")).toHaveLength(1);
});

test("a full page of rows shows More before anything else is asked for", async () => {
  const full = Array.from({ length: 100 }, (_, index) => ({ ...write, id: `n${index}`, title: `Note ${index}` }));
  page({ "GET /api/boards/b1/archive?offset=0": () => json(full) });
  expect(await screen.findByRole("button", { name: "More" })).toBeInTheDocument();
});

test("Bring back a list sends the change, says so, reads the archive again and moves focus to its heading", async () => {
  const calls = page({
    "POST /api/lists/l2": none,
    "GET /api/boards/b1/archive?offset=0": [() => json(rows), () => json([write, idea])],
  });
  await userEvent.click(await screen.findByRole("button", { name: "Bring back Doing" }));
  expect(await screen.findByRole("status")).toHaveTextContent("Brought back the list.");
  expect(calls.filter((call) => call.route === "POST /api/lists/l2")[0].body).toEqual({ archived: false });
  expect(screen.queryByRole("button", { name: "Bring back Doing" })).toBeNull();
  expect(screen.getByRole("heading", { name: "Archive" })).toHaveFocus();
});

test("a list that cannot be brought back says why, and stays in the archive", async () => {
  page({ "POST /api/lists/l2": refused(409, "The board is full.") });
  await userEvent.click(await screen.findByRole("button", { name: "Bring back Doing" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("The board is full.");
  expect(screen.getByRole("button", { name: "Bring back Doing" })).toBeInTheDocument();
  expect(screen.getByRole("heading", { name: "Archive" })).not.toHaveFocus();
});

test("a list says that its cards which were not archived come back with it", async () => {
  page();
  const item = (await screen.findByText("Doing")).closest("li");
  expect(item).toHaveTextContent("Its cards that were not archived come back with it.");
});

test("a card opens in the dialog from the archive", async () => {
  const onOpen = vi.fn();
  page({}, { onOpen });
  await userEvent.click(await screen.findByRole("button", { name: "Write" }));
  expect(onOpen).toHaveBeenCalledWith("c1");
});

test("Bring back a card sends the change and takes the card out of the archive", async () => {
  const calls = page({
    "POST /api/cards/c1": none,
    "GET /api/boards/b1/archive?offset=0": [() => json(rows), () => json([idea, doing])],
  });
  await userEvent.click(await screen.findByRole("button", { name: "Bring back Write" }));
  expect(await screen.findByRole("status")).toHaveTextContent("Brought back the card.");
  expect(calls.filter((call) => call.route === "POST /api/cards/c1")[0].body).toEqual({ archived: false });
  expect(screen.queryByRole("button", { name: "Bring back Write" })).toBeNull();
});

test("a card that cannot be brought back says why", async () => {
  page({ "POST /api/cards/c1": refused(409, "The card is full.") });
  await userEvent.click(await screen.findByRole("button", { name: "Bring back Write" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("The card is full.");
});

test("a card whose list is archived says that it shows again only when the list is back", async () => {
  page();
  const item = (await screen.findByRole("button", { name: "Old idea" })).closest("li");
  expect(item).toHaveTextContent("Its list is archived. It shows on the board when the list is back.");
  const other = screen.getByRole("button", { name: "Write" }).closest("li");
  expect(other).not.toHaveTextContent("Its list is archived");
});

test("a viewer reads the archive and opens a card, and sees no Bring back", async () => {
  const onOpen = vi.fn();
  page({}, { onOpen, viewer: true });
  await userEvent.click(await screen.findByRole("button", { name: "Old idea" }));
  expect(onOpen).toHaveBeenCalledWith("c2");
  expect(screen.queryByRole("button", { name: /Bring back/ })).toBeNull();
});
