import { act, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { expect, test } from "vitest";
import Boards from "@/app/boards/page";
import { DOTS } from "@/lib/boards";
import { router } from "./navigation";
import { Boundary, config, json, notFoundDigest, open, signedOut } from "./server";

type Routes = Parameters<typeof open>[1];

const on = () => json({ ...config, boards: true });
const none = () => new Response(null, { status: 204 });
const refused = (status: number, detail: string) => () => json({ detail }, status);

const crew = { id: "t1", name: "Crew", role: "owner", pro: false };
const band = { id: "t2", name: "Band", role: "member", pro: true };
const plan = { id: "b1", title: "Plan", colour: "blue", archived: false };
const old = { id: "b2", title: "Old", colour: "grey", archived: true };
const launch = { id: "b3", title: "Launch", colour: "green", archived: false };
const gigs = { id: "b4", title: "Gigs", colour: "pink", archived: false };

/** The team's page: its limit, or none for a pro team. */
const info = (team: object, limits: { people: number; boards: number } | null = { people: 10, boards: 10 }) => json({ ...team, limits, people: [], invites: [] });

const hit = (id: string, title: string, board: { id: string; title: string }) => ({
  id,
  list_id: "l1",
  title,
  due_at: null,
  due_done: false,
  label_ids: [],
  people_ids: [],
  checklist: { done: 0, total: 0 },
  comment_count: 0,
  file_count: 0,
  has_description: false,
  board_id: board.id,
  board_title: board.title,
});

/** An answer that is sent by hand, when the test chooses. */
function held() {
  let send!: (response: Response) => void;
  const pending = new Promise<Response>((resolve) => {
    send = resolve;
  });
  return { answer: () => pending, send };
}

const settle = () =>
  act(
    () =>
      new Promise<void>((resolve) => {
        setTimeout(resolve, 10);
      }),
  );

/** The overview with Crew, a free team, as the only team unless the routes add more. */
function overview(routes: Routes = {}) {
  return open(<Boards />, {
    "GET /api/config": on,
    "GET /api/teams": () => json([crew]),
    "GET /api/teams/t1": () => info(crew),
    "GET /api/teams/t1/boards": () => json([plan, old, launch]),
    "GET /api/teams/t1/templates": () => json({ ours: [], team: [] }),
    ...routes,
  });
}

const region = (name: string) => screen.findByRole("region", { name });
const sent = (calls: ReturnType<typeof open>, route: string) => calls.filter((call) => call.route === route);

test("is not there while boards are off", async () => {
  open(
    <Boundary>
      <Boards />
    </Boundary>,
  );
  expect(await screen.findByText(notFoundDigest)).toBeInTheDocument();
});

test("sends a signed out visitor to log in", async () => {
  overview({ "GET /api/auth/me": signedOut });
  await waitFor(() => expect(router.replace).toHaveBeenCalledWith("/login"));
});

test("says when there is no team yet, with a link to make one", async () => {
  overview({ "GET /api/teams": () => json([]) });
  expect(await screen.findByText(/no team yet/)).toBeInTheDocument();
  expect(screen.getByRole("link", { name: "Make a team" })).toHaveAttribute("href", "/teams");
  expect(screen.queryByRole("searchbox", { name: "Search cards" })).toBeNull();
});

test("shows why the teams did not load", async () => {
  overview({ "GET /api/teams": refused(500, "Something went wrong. Try again.") });
  expect(await screen.findByRole("alert")).toHaveTextContent("Something went wrong. Try again.");
});

test("lists each team's boards that are not archived, each a link to the board", async () => {
  overview({
    "GET /api/teams": () => json([crew, band]),
    "GET /api/teams/t2": () => info(band, null),
    "GET /api/teams/t2/boards": () => json([gigs]),
    "GET /api/teams/t2/templates": () => json({ ours: [], team: [] }),
  });
  expect(await within(await region("Crew")).findByRole("link", { name: "Plan" })).toHaveAttribute("href", "/boards/b1");
  expect(within(await region("Crew")).queryByRole("link", { name: "Old" })).toBeNull();
  expect(await within(await region("Band")).findByRole("link", { name: "Gigs" })).toHaveAttribute("href", "/boards/b4");
});

test("shows each board's colour as a swatch beside its title", async () => {
  overview();
  const link = await within(await region("Crew")).findByRole("link", { name: "Launch" });
  expect(link.firstElementChild).toHaveClass(DOTS.green);
  expect(link.firstElementChild).toHaveAttribute("aria-hidden", "true");
});

test("shows how many of a free team's boards are used, without the archived ones", async () => {
  overview();
  expect(await screen.findByText("2 of 10 boards on the free plan.")).toBeInTheDocument();
});

test("shows no limit for a pro team, and says when it has no boards", async () => {
  overview({
    "GET /api/teams": () => json([band]),
    "GET /api/teams/t2": () => info(band, null),
    "GET /api/teams/t2/boards": () => json([]),
    "GET /api/teams/t2/templates": () => json({ ours: [], team: [] }),
  });
  expect(await within(await region("Band")).findByText("No boards yet.")).toBeInTheDocument();
  expect(within(await region("Band")).queryByText(/on the free plan/)).toBeNull();
});

test("keeps archived boards behind a button, and hides them again", async () => {
  overview();
  const crewRegion = await region("Crew");
  expect(within(crewRegion).queryByRole("link", { name: "Old" })).toBeNull();
  await userEvent.click(await within(crewRegion).findByRole("button", { name: "Show archived boards" }));
  expect(within(crewRegion).getByRole("link", { name: "Old" })).toHaveAttribute("href", "/boards/b2");
  await userEvent.click(within(crewRegion).getByRole("button", { name: "Hide archived boards" }));
  expect(within(crewRegion).queryByRole("link", { name: "Old" })).toBeNull();
});

test("brings an archived board back, and shows it with the boards", async () => {
  const calls = overview({
    "POST /api/boards/b2": none,
    "GET /api/teams/t1/boards": [() => json([plan, old, launch]), () => json([plan, { ...old, archived: false }, launch])],
    "GET /api/teams/t1/templates": () => json({ ours: [], team: [] }),
  });
  const crewRegion = await region("Crew");
  await userEvent.click(await within(crewRegion).findByRole("button", { name: "Show archived boards" }));
  await userEvent.click(within(crewRegion).getByRole("button", { name: "Bring back Old" }));
  expect(await within(crewRegion).findByText("Brought back Old.")).toBeInTheDocument();
  expect(sent(calls, "POST /api/boards/b2")[0].body).toEqual({ archived: false });
  expect(within(crewRegion).getAllByRole("link", { name: "Old" })).toHaveLength(1);
});

test("says why a board could not be brought back", async () => {
  overview({ "POST /api/boards/b2": refused(409, "Free teams hold 10 boards. Archive one first.") });
  const crewRegion = await region("Crew");
  await userEvent.click(await within(crewRegion).findByRole("button", { name: "Show archived boards" }));
  await userEvent.click(within(crewRegion).getByRole("button", { name: "Bring back Old" }));
  expect(await within(crewRegion).findByRole("alert")).toHaveTextContent("Free teams hold 10 boards.");
});

test("a viewer reads the boards and sees no control that changes one", async () => {
  const viewer = { ...crew, role: "viewer" };
  overview({ "GET /api/teams": () => json([viewer]), "GET /api/teams/t1": () => info(viewer) });
  const crewRegion = await region("Crew");
  await userEvent.click(await within(crewRegion).findByRole("button", { name: "Show archived boards" }));
  expect(within(crewRegion).getByRole("link", { name: "Old" })).toBeInTheDocument();
  expect(within(crewRegion).queryByRole("button", { name: "Bring back Old" })).toBeNull();
  expect(within(crewRegion).queryByLabelText("Board name")).toBeNull();
});

test("makes a board in a team and opens it", async () => {
  const calls = overview({ "POST /api/teams/t1/boards": () => json({ ...plan, id: "b9", title: "Day" }, 201) });
  const crewRegion = await region("Crew");
  await userEvent.click(within(crewRegion).getByRole("button", { name: "New board" }));
  await userEvent.type(await screen.findByLabelText("Board name"), "Launch day");
  await userEvent.selectOptions(screen.getByLabelText("Colour"), "green");
  await userEvent.click(within(screen.getByRole("dialog", { name: "New board in Crew" })).getByRole("button", { name: "Make the board" }));
  await waitFor(() => expect(router.push).toHaveBeenCalledWith("/boards/b9"));
  expect(sent(calls, "POST /api/teams/t1/boards")[0].body).toEqual({ title: "Launch day", colour: "green" });
});

test("the New board panel shuts with its Close button, and when the browser closes it", async () => {
  overview();
  const crewRegion = await region("Crew");
  await userEvent.click(within(crewRegion).getByRole("button", { name: "New board" }));
  await userEvent.click(screen.getByRole("button", { name: "Close" }));
  expect(screen.queryByRole("dialog", { name: "New board in Crew" })).toBeNull();
  await userEvent.click(within(crewRegion).getByRole("button", { name: "New board" }));
  (screen.getByRole("dialog", { name: "New board in Crew" }) as HTMLDialogElement).close();
  expect(screen.queryByRole("dialog", { name: "New board in Crew" })).toBeNull();
});

test("says why a board was not made", async () => {
  overview({ "POST /api/teams/t1/boards": refused(409, "Free teams hold 10 boards. Archive one first.") });
  const crewRegion = await region("Crew");
  await userEvent.click(within(crewRegion).getByRole("button", { name: "New board" }));
  await userEvent.type(await screen.findByLabelText("Board name"), "Launch day");
  await userEvent.click(within(screen.getByRole("dialog", { name: "New board in Crew" })).getByRole("button", { name: "Make the board" }));
  expect(await within(screen.getByRole("dialog", { name: "New board in Crew" })).findByRole("alert")).toHaveTextContent("Free teams hold 10 boards.");
  expect(router.push).not.toHaveBeenCalled();
});

test("one team that cannot be read does not hide the others", async () => {
  overview({
    "GET /api/teams": () => json([crew, band]),
    "GET /api/teams/t2": () => info(band, null),
    "GET /api/teams/t2/boards": refused(500, "Band is not here."),
    "GET /api/teams/t2/templates": () => json({ ours: [], team: [] }),
  });
  expect(await within(await region("Band")).findByRole("alert")).toHaveTextContent("Band is not here.");
  expect(await within(await region("Crew")).findByRole("link", { name: "Plan" })).toBeInTheDocument();
});

test("searches every team and shows the cards under each team's name", async () => {
  overview({
    "GET /api/teams": () => json([crew, band]),
    "GET /api/teams/t2": () => info(band, null),
    "GET /api/teams/t2/boards": () => json([gigs]),
    "GET /api/teams/t2/templates": () => json({ ours: [], team: [] }),
    "GET /api/teams/t1/search?q=launch": () => json([hit("c1", "Launch notes", launch)]),
    "GET /api/teams/t2/search?q=launch": () => json([]),
  });
  await userEvent.type(await screen.findByRole("searchbox", { name: "Search cards" }), "launch");
  await userEvent.click(screen.getByRole("button", { name: "Search" }));
  const results = await screen.findByRole("region", { name: "Search results" });
  expect(within(results).getByRole("heading", { name: "Crew" })).toBeInTheDocument();
  expect(within(results).getByRole("link", { name: "Launch notes" })).toHaveAttribute("href", "/boards/b3?card=c1");
  expect(within(results).getByText("on Launch")).toBeInTheDocument();
  expect(within(results).getByRole("heading", { name: "Band" })).toBeInTheDocument();
  expect(within(results).getByText("No cards found.")).toBeInTheDocument();
});

test("a team whose search fails does not hide the cards of the others", async () => {
  overview({
    "GET /api/teams": () => json([crew, band]),
    "GET /api/teams/t2": () => info(band, null),
    "GET /api/teams/t2/boards": () => json([gigs]),
    "GET /api/teams/t2/templates": () => json({ ours: [], team: [] }),
    "GET /api/teams/t1/search?q=launch": () => json([hit("c1", "Launch notes", launch)]),
    "GET /api/teams/t2/search?q=launch": refused(500, "Band search is down."),
  });
  await userEvent.type(await screen.findByRole("searchbox", { name: "Search cards" }), "launch");
  await userEvent.click(screen.getByRole("button", { name: "Search" }));
  const results = await screen.findByRole("region", { name: "Search results" });
  expect(within(results).getByRole("alert")).toHaveTextContent("Band search is down.");
  expect(within(results).getByRole("link", { name: "Launch notes" })).toBeInTheDocument();
});

test("ignores the answer to an older search", async () => {
  const waiting = held();
  overview({
    "GET /api/teams/t1/search?q=old": waiting.answer,
    "GET /api/teams/t1/search?q=new": () => json([hit("c2", "New card", launch)]),
  });
  const box = await screen.findByRole("searchbox", { name: "Search cards" });
  await userEvent.type(box, "old");
  await userEvent.click(screen.getByRole("button", { name: "Search" }));
  expect(await screen.findByText("Searching")).toBeInTheDocument();
  await userEvent.clear(box);
  await userEvent.type(box, "new");
  await userEvent.click(screen.getByRole("button", { name: "Search" }));
  expect(await screen.findByRole("link", { name: "New card" })).toBeInTheDocument();
  await act(async () => waiting.send(json([hit("c1", "Old card", plan)])));
  await settle();
  expect(screen.queryByRole("link", { name: "Old card" })).toBeNull();
  expect(screen.getByRole("link", { name: "New card" })).toBeInTheDocument();
});
